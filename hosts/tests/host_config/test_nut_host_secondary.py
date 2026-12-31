#!/usr/bin/env python3
"""Guards on the host-side secondary upsmon — the process that performs the real poweroff.

daniel-box draws from the UPS: `upsc` sampled against a modulated 16-core burn moves
ups.load by ~5 points ≈ 45 W, three transitions phase-locked across two cycles. Without a
secondary upsmon it has no orderly shutdown at all: no /etc/nut, no nut-monitor, no cron,
no HA automation with a power-off action.

THE ENDPOINT IS PINNED. The nut Service pins its clusterIP, and daniel-box's package renders that
literal address. An address nothing re-resolves would install a shutdown chain that never fires,
indistinguishable from a working one until the power cut it exists for.

Run: uv run pytest hosts/tests/host_config/test_nut_host_secondary.py
"""

import re

from _host_packages import installed_check_list
import _host_packages
import pytest
from lib import yaml_fast
from _helpers import K8S_ROLES
from _k8s_render import render_role_template

from _shell_render import rendered_shell_text
from lib.estate import shared_vars
from lib.json_types import as_list, as_object
from lib.proc_testing import fake_bin, run, write_exec
from lib.repo_paths import REPO


NUT_DEFAULTS = K8S_ROLES / "nut" / "defaults" / "main.yml"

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
    package = _host_packages.package("daniel-box")
    template = "/usr/lib/homelab/secret-templates/etc/nut/upsmon.conf"
    monitor = [
        ln
        for ln in package.files[template][0].decode().splitlines()
        if ln.startswith("MONITOR ")
    ]
    assert len(monitor) == 1, f"expected one MONITOR line, got {monitor}"
    assert monitor[0].split()[1] == f"apc-ups@{pin}"
    # A primary would wait for this host, which has no other secondary to wait for.
    assert monitor[0].split()[-1] == "secondary"


@pytest.mark.parametrize("host", ["daniel-box", "daniel-server"])
def test_a_ups_last_seen_in_alarm_or_off_is_not_presumed_dead(host):
    """upsmon's defaults power a host off at once when upsd goes away after either status.

    A restart of the nut pod drops the connection, so a worn-battery alarm would power off both
    nodes with mains on.
    """
    package = _host_packages.package(host)
    template = "/usr/lib/homelab/secret-templates/etc/nut/upsmon.conf"
    directives = package.files[template][0].decode().splitlines()
    assert "ALARMCRITICAL 0" in directives
    assert "OFFDURATION -1" in directives


# Too short stops the control plane during a blip the battery would have carried; too long spends
# the runtime the poweroffs need.


def onbatt_delay_verdict(delay: int) -> str | None:
    """Return why `delay` is wrong while a second host is armed, or None inside the band."""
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
    """The band holds because a control-plane node is armed beside ups_host."""
    assert _armed_hosts_beyond_ups_host() == ["daniel-box"]


def test_the_repos_onbatt_delay_suits_its_arming():
    defaults: dict = as_object(
        yaml_fast.safe_load(NUT_DEFAULTS.read_text()), "nut defaults/main.yml"
    )
    reason = onbatt_delay_verdict(defaults["nut_onbatt_shutdown_delay"])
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


def _ups_conf_lines() -> list[str]:
    secret = as_object(
        yaml_fast.safe_load(render_role_template("nut", "config-secret.yaml")),
        "nut config-secret.yaml",
    )
    files = as_object(secret["stringData"], "stringData")
    return [line.strip() for line in str(files["ups.conf"]).splitlines()]


def test_the_driver_sets_low_battery_early_enough_to_stop_and_after_the_timer():
    """The override acts only with ignorelb, and the reading it is compared with can be 30 s old."""
    lines = _ups_conf_lines()
    assert "ignorelb" in lines
    [runtime_low] = [
        int(line.split("=")[1])
        for line in lines
        if line.startswith("override.battery.runtime.low ")
    ]
    defaults: dict = as_object(
        yaml_fast.safe_load(NUT_DEFAULTS.read_text()), "nut defaults/main.yml"
    )
    timer_leaves = MEASURED_RUNTIME_S - defaults["nut_onbatt_shutdown_delay"]
    assert SHUTDOWN_RESERVE_S + 30 <= runtime_low <= timer_leaves


def test_the_ups_driver_runs_as_root():
    """As `nut` the driver can open the UPS only if the host widens the device node's mode."""
    assert "user = root" in _ups_conf_lines()


@pytest.mark.parametrize("host", ["daniel-box", "daniel-server"])
def test_a_package_install_cannot_refuse_the_poweroff(host):
    """logind refuses a plain poweroff under apt's block inhibitor, and upsmon never retries."""
    package = _host_packages.package(host)
    template = "/usr/lib/homelab/secret-templates/etc/nut/upsmon.conf"
    directives = package.files[template][0].decode().splitlines()
    assert (
        'SHUTDOWNCMD "/usr/bin/systemctl poweroff --check-inhibitors=no"' in directives
    )
    # At 0, upsmon runs and never powers the host off, and its health check stays green.
    assert "MINSUPPLIES 1" in directives


def test_a_delay_below_the_blip_window_is_flagged():
    """The original short delay, which is what made arming a regression rather than a fix."""
    assert onbatt_delay_verdict(120) is not None


def test_a_delay_that_outlasts_the_battery_is_flagged():
    assert onbatt_delay_verdict(535) is not None


# The `wait_for` proves reachability once, at deploy; these guard the 10-minute check, where a wrong
# address or leaked credential looks like a working one.

WATCHDOG = rendered_shell_text(
    "components", "nut-secondary", "ups-secondary-health.sh.j2"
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
        env={
            "TEXTFILE_DIR": str(textfile_dir),
            "CHECK_LIST": installed_check_list(tmp_path),
            "PATH": "/usr/bin:/bin",
        },
        stub_bin=stubs,
        check=True,
    )
    prom = (textfile_dir / _PROM).read_text()
    sample = re.search(r"^homelab_check_success\{[^}]*\} (\d)$", prom, re.M)
    assert sample, prom
    return int(sample.group(1)), result.stderr, prom


@pytest.mark.parametrize(
    "status",
    [
        "OL CHRG",
        # Battery state is the UPS* rules' job; a down here would page one event twice.
        "OB DISCHRG",
    ],
)
def test_a_healthy_upsd_reports_up_on_line_power_and_on_battery(tmp_path, status):
    success, stderr, _ = _run_watchdog(tmp_path, upsc=f"echo '{status}'\n")
    assert success == 1
    assert f"upsd reachable at {_ENDPOINT} (ups.status={status})" in stderr


@pytest.mark.parametrize(
    ("broken", "reasons"),
    [
        pytest.param({"conf": None}, ["is unreadable"], id="unreadable-conf"),
        pytest.param(
            {"conf": "MINSUPPLIES 1\nPOLLFREQ 5\n"},
            ["no MONITOR line"],
            id="no-monitor-line",
        ),
        pytest.param(
            {"unit": "inactive"}, ["nut-monitor is inactive"], id="inactive-nut-monitor"
        ),
        pytest.param(
            {"upsc": "echo 'Error: Connection refused' >&2\nexit 1\n"},
            [f"upsd unreachable at {_ENDPOINT}", "Connection refused"],
            id="unreachable-upsd",
        ),
        # The SSL line upsc prints on stderr must not make the status look non-empty.
        pytest.param(
            {"upsc": "exit 0\n"},
            ["returned an empty ups.status"],
            id="empty-status",
        ),
    ],
)
def test_a_broken_link_to_upsd_reports_down(tmp_path, broken, reasons):
    success, stderr, _ = _run_watchdog(tmp_path, **broken)
    assert success == 0
    assert [r for r in reasons if r not in stderr] == [], stderr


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
