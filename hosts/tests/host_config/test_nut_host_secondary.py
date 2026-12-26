#!/usr/bin/env python3
"""Guards on the host-side secondary upsmon — the process that performs the real poweroff.

daniel-box draws from the UPS: `upsc` sampled against a modulated 16-core burn moves
ups.load by ~5 points ≈ 45 W, three transitions phase-locked across two cycles. Without a
secondary upsmon it has no orderly shutdown at all: no /etc/nut, no nut-monitor, no cron,
no HA automation with a power-off action.

Two properties are load-bearing here, and each one fails in a way that looks like success:

THE HOST HALF IS PACKAGE-OWNED. Since H4.3c the homelab-daniel-server package installs the udev
rule, and since H7.33 both cluster nodes' packages install the secondary upsmon. The role is one
unconditional `end_role`, so one path never has two writers.

THE ENDPOINT IS PINNED. The nut Service pins its clusterIP, and daniel-box's package renders that
literal address. An address nothing re-resolves would install a shutdown chain that never fires,
indistinguishable from a working one until the power cut it exists for.

Run: uv run pytest hosts/tests/host_config/test_nut_host_secondary.py
"""

import re

import pytest

from lib import yaml_fast
from _helpers import K8S_ROLES
from _k8s_render import render_role_template

from _shell_render import rendered_shell_text
from lib.estate import shared_vars
from lib.json_types import as_list, as_object
from lib.proc_testing import fake_bin, run, write_exec
from lib.repo_paths import REPO
from renderer.renderer_lib import host as host_mode


NUT_DEFAULTS = K8S_ROLES / "nut" / "defaults" / "main.yml"
NUT_COMPONENT = REPO / "hosts" / "components" / "nut-secondary" / "component.yml"
NUT_WATCHDOG_UNIT = NUT_COMPONENT.parent / "units" / "homelab-ups-watchdog.service.j2"

# The lowest `battery.runtime` the UPS has reported (`k8s/roles/nut/CLAUDE.md`). Runtime falls with
# battery age and load, so read it again before raising the delay.
MEASURED_RUNTIME_S = 765
# The slowest poweroff on record (184 s), up to 22 s of unmounts after the journal stops, and
# 25 s for both hosts to see FSD.
SHUTDOWN_RESERVE_S = 184 + 22 + 25
# Residential outages are mostly shorter than this, and stopping inside that window trades a clean
# shutdown for a full cluster restart.
BLIP_RIDE_OUT_S = 300


def test_daniel_boxs_package_names_the_pinned_clusterip():
    """A cross-node secondary cannot use the pod's loopback hostPort; it names the pinned Service.

    This pins the rendered Service and the rendered MONITOR line to `nut_k8s_cluster_ip`.
    """
    pin = shared_vars()["nut_k8s_cluster_ip"]
    service: dict = as_object(
        yaml_fast.safe_load(
            render_role_template(
                "nut", "service.yaml", {"nut_k8s_cluster_ip": "10.43.0.9"}
            )
        ),
        "nut service.yaml",
    )
    assert service["spec"]["clusterIP"] == "10.43.0.9"
    package = host_mode.render_host("daniel-box")
    template = "/usr/lib/homelab/secret-templates/etc/nut/upsmon.conf"
    monitor = [
        ln
        for ln in package.files[template][0].decode().splitlines()
        if ln.startswith("MONITOR ")
    ]
    assert len(monitor) == 1, f"expected one MONITOR line, got {monitor}"
    assert monitor[0].split()[1] == f"apc-ups@{pin}"


@pytest.mark.parametrize("host", ["daniel-box", "daniel-server"])
def test_a_ups_last_seen_in_alarm_or_off_is_not_presumed_dead(host):
    """upsmon's defaults power a host off at once when upsd goes away after either status.

    A restart of the nut pod drops the connection, so a worn-battery alarm would power off both
    nodes with mains on.
    """
    package = host_mode.render_host(host)
    template = "/usr/lib/homelab/secret-templates/etc/nut/upsmon.conf"
    directives = package.files[template][0].decode().splitlines()
    assert "ALARMCRITICAL 0" in directives
    assert "OFFDURATION -1" in directives


def test_daniel_boxs_watchdog_unit_loads_no_credential():
    """M6 batch B4's Cutover-2 dropped the Kuma push, the only reader of the token."""
    package = host_mode.render_host("daniel-box")
    unit = package.files["/usr/lib/systemd/system/homelab-ups-watchdog.service"][0]
    assert b"LoadCredential=" not in unit
    # B4's token PR retired the token.
    assert "ups_secondary_push_token" not in package.credentials


# Too short stops the control plane during a blip the battery would have carried; too long spends
# the runtime the poweroffs need.


def onbatt_delay_verdict(delay: int, armed_beyond_ups_host: bool) -> str | None:
    """Return why `delay` is wrong for this arming, or None if it is inside the band.

    Pure so both arms can be exercised: the repo's real values are checked below, and the
    rejecting inputs prove the check can still go red.
    """
    if not armed_beyond_ups_host:
        return None
    if delay < BLIP_RIDE_OUT_S:
        return (
            "delay %ds stops an armed control-plane node inside the %ds blip window; most "
            "outages end sooner, so this trades a clean stop for a full cluster restart"
            % (delay, BLIP_RIDE_OUT_S)
        )
    ceiling = MEASURED_RUNTIME_S - SHUTDOWN_RESERVE_S
    if delay > ceiling:
        return (
            "delay %ds leaves under the %ds reserve against %ds of measured runtime; the "
            "poweroffs would race the battery, and low battery would become the real trigger"
            % (delay, SHUTDOWN_RESERVE_S, MEASURED_RUNTIME_S)
        )
    return None


def _armed_hosts_beyond_ups_host() -> list[str]:
    """Hosts other than ups_host whose package lists the nut-secondary component."""
    ups_host = shared_vars()["ups_host"]
    return [
        path.parent.name
        for path in sorted((REPO / "hosts").glob("*/package.yml"))
        if path.parent.name != ups_host
        and "nut-secondary"
        in as_list(
            as_object(yaml_fast.safe_load(path.read_text()), "package.yml")[
                "components"
            ],
            "components",
        )
    ]


def test_daniel_box_counts_as_armed_beyond_ups_host():
    """The census must find the one armed host it exists to find, or the band check is vacuous."""
    assert _armed_hosts_beyond_ups_host() == ["daniel-box"]


def test_the_repos_onbatt_delay_suits_its_arming():
    """The live pairing of arm flags and timer must sit inside the band."""
    defaults: dict = as_object(
        yaml_fast.safe_load(NUT_DEFAULTS.read_text()), "nut defaults/main.yml"
    )
    delay = defaults["nut_onbatt_shutdown_delay"]
    reason = onbatt_delay_verdict(delay, bool(_armed_hosts_beyond_ups_host()))
    assert reason is None, reason


def test_the_runtime_alert_fires_while_a_clean_stop_still_fits():
    """A raised delay needs a raised alert, or an aged battery runs out with no warning."""
    defaults: dict = as_object(
        yaml_fast.safe_load(NUT_DEFAULTS.read_text()), "nut defaults/main.yml"
    )
    rules = K8S_ROLES / "observability" / "files" / "rules" / "hosts.yaml"
    [threshold] = re.findall(
        r"network_ups_tools_battery_runtime\) < (\d+)", rules.read_text()
    )
    clean_stop = defaults["nut_onbatt_shutdown_delay"] + SHUTDOWN_RESERVE_S
    assert clean_stop <= int(threshold) < MEASURED_RUNTIME_S


def test_a_delay_inside_the_band_is_clean():
    assert onbatt_delay_verdict(300, True) is None
    assert onbatt_delay_verdict(534, True) is None


def test_a_delay_below_the_blip_window_is_flagged():
    """The original short delay, which is what made arming a regression rather than a fix."""
    assert onbatt_delay_verdict(120, True) is not None


def test_a_delay_that_outlasts_the_battery_is_flagged():
    assert onbatt_delay_verdict(535, True) is not None


def test_the_band_binds_only_once_a_second_host_is_armed():
    """With ups_host alone armed, an agent node stopping early is its own business."""
    assert onbatt_delay_verdict(120, False) is None


# The `wait_for` proves reachability once, at deploy; these guard the 10-minute check, where a wrong
# address or leaked credential looks like a working one.

WATCHDOG = rendered_shell_text(
    "components", "nut-secondary", "ups-secondary-health.sh.j2"
)
NUT_HOST_DEFAULTS: dict = as_object(
    yaml_fast.safe_load((NUT_COMPONENT.parent / "defaults" / "main.yml").read_text()),
    "nut-secondary defaults/main.yml",
)

# The fifth field is a fake stand-in for the credential, which no output may carry.
_FAKE_CREDENTIAL = "not-a-real-value-xyz"
_MONITOR_LINE = f"MONITOR apc-ups@10.43.171.124 1 upsmon {_FAKE_CREDENTIAL} secondary\n"
_ENDPOINT = "apc-ups@10.43.171.124"
_REAL_LIB = "/usr/lib/homelab/homelab-check-lib.sh"
_CHECK_LIB = (
    REPO / "hosts" / "components" / "check-lib" / "files" / "homelab-check-lib.sh"
)
_PROM = "ups-secondary-health.prom"
_SSL_NOISE = "Init SSL without certificate database"


def _run_watchdog(
    tmp_path,
    *,
    conf: str | None = _MONITOR_LINE,
    unit="active",
    upsc="echo 'OL CHRG'\n",
):
    """Run the rendered watchdog once; return (homelab_check_success, stderr, textfile text).

    `conf` is the upsmon.conf text, or None for no file. `unit` is what the fake
    `systemctl is-active` prints. `upsc` is the body of the fake, which prints the SSL line
    on stderr first, as the real one does on every call.
    """
    match = re.search(r"^UPSMON_CONF=(\S+)$", WATCHDOG, re.M)
    assert match and _REAL_LIB in WATCHDOG, "the watchdog changed shape"
    conf_path = tmp_path / "upsmon.conf"
    if conf is not None:
        conf_path.write_text(conf)
    script = write_exec(
        tmp_path / "ups-secondary-health.sh",
        WATCHDOG.replace(_REAL_LIB, str(_CHECK_LIB)).replace(
            match.group(1), str(conf_path)
        ),
    )
    stubs = fake_bin(
        tmp_path / "bin",
        systemctl=(
            '[ "$*" = "is-active nut-monitor" ] || { echo unknown; exit 3; }\n'
            f"echo '{unit}'\n[ '{unit}' = active ]\n"
        ),
        upsc=(
            f"echo '{_SSL_NOISE}' >&2\n"
            f'[ "$*" = "{_ENDPOINT} ups.status" ] || '
            "{ echo 'Error: wrong arguments' >&2; exit 1; }\n"
            f"{upsc}"
        ),
    )
    textfile_dir = tmp_path / "textfile"
    textfile_dir.mkdir()
    result = run(
        ["bash", str(script)],
        env={"TEXTFILE_DIR": str(textfile_dir), "PATH": "/usr/bin:/bin"},
        stub_bin=stubs,
        check=True,
    )
    prom = (textfile_dir / _PROM).read_text()
    sample = re.search(r"^homelab_check_success\{[^}]*\} (\d)$", prom, re.M)
    assert sample, prom
    return int(sample.group(1)), result.stderr, prom


def test_a_healthy_upsd_on_line_power_reports_up(tmp_path):
    success, stderr, _ = _run_watchdog(tmp_path)
    assert success == 1
    assert f"upsd reachable at {_ENDPOINT} (ups.status=OL CHRG)" in stderr


def test_a_healthy_upsd_on_battery_still_reports_up(tmp_path):
    """Battery state is the UPS* rules' job; paging on OB here double-pages one event."""
    success, stderr, _ = _run_watchdog(tmp_path, upsc="echo 'OB DISCHRG'\n")
    assert success == 1
    assert "ups.status=OB DISCHRG" in stderr


def test_an_unreadable_conf_reports_down(tmp_path):
    success, stderr, _ = _run_watchdog(tmp_path, conf=None)
    assert success == 0
    assert "is unreadable" in stderr


def test_a_conf_without_a_monitor_line_reports_down(tmp_path):
    success, stderr, _ = _run_watchdog(tmp_path, conf="MINSUPPLIES 1\nPOLLFREQ 5\n")
    assert success == 0
    assert "no MONITOR line" in stderr


def test_an_inactive_nut_monitor_reports_down(tmp_path):
    success, stderr, _ = _run_watchdog(tmp_path, unit="inactive")
    assert success == 0
    assert "nut-monitor is inactive" in stderr


def test_an_unreachable_upsd_reports_down(tmp_path):
    success, stderr, _ = _run_watchdog(
        tmp_path, upsc="echo 'Error: Connection refused' >&2\nexit 1\n"
    )
    assert success == 0
    assert f"upsd unreachable at {_ENDPOINT}" in stderr
    assert "Connection refused" in stderr


def test_an_empty_ups_status_reports_down(tmp_path):
    """The SSL line upsc prints on stderr must not make the status look non-empty."""
    success, stderr, _ = _run_watchdog(tmp_path, upsc="exit 0\n")
    assert success == 0
    assert "returned an empty ups.status" in stderr


def test_a_multi_line_status_is_logged_on_one_line(tmp_path):
    _, stderr, _ = _run_watchdog(tmp_path, upsc="printf 'OL\\nCHRG\\n'\n")
    assert "(ups.status=OL CHRG)" in stderr


def test_no_run_prints_the_monitor_credential(tmp_path):
    """The extraction is field-scoped awk, so field 5 never reaches syslog or the textfile."""
    _, stderr, prom = _run_watchdog(tmp_path)
    assert _FAKE_CREDENTIAL not in stderr + prom


def test_the_watchdog_reads_the_deployed_conf_not_an_ansible_var():
    """A templated address could differ from the file upsmon actually reads.

    The check would then pass against an address upsmon does not use, reproducing the
    blindness it exists to remove.
    """
    assert "UPSMON_CONF=/var/lib/homelab-secrets/etc/nut/upsmon.conf" in WATCHDOG
    assert "nut_host_upsd_host" not in WATCHDOG


def test_the_watchdog_logs_above_the_journald_store_cap():
    """journald here is capped at MaxLevelStore=notice, so an info line never reaches Loki.

    The watchdog logs on stderr, which the unit's stream stores at the unit's SyslogLevel.
    """
    unit = NUT_WATCHDOG_UNIT.read_text().splitlines()
    assert "SyslogLevel=notice" in unit
    assert "SyslogIdentifier=ups-secondary-health" in unit
    assert '"status=${STATUS} ${MSG}" >&2' in WATCHDOG


def test_the_watchdog_is_armable_and_armed():
    assert NUT_HOST_DEFAULTS["nut_host_watchdog_armed"] is True
    component: dict = as_object(
        yaml_fast.safe_load(NUT_COMPONENT.read_text()), "nut-secondary component.yml"
    )
    enable = component["enable"]
    assert component["checks"]["ups-secondary-health"]["on_calendar"] == "*:0/10"
    assert enable["homelab-ups-watchdog.timer"]["when"] == "nut_host_watchdog_armed"
