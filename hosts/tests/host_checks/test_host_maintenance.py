"""The weekly host-maintenance crons write a textfile verdict their rules read.

The apt autoremove, dpkg purge and firmware update crons run through
`files/host-maintenance.sh`, and three properties hold:

THE VERDICT IS THE JOB'S OWN EXIT CODE. fwupdmgr exits 2 when there is nothing to update, the
normal weekly case, so 2 is a success there and nowhere else. A failed purge inside the dpkg
pipeline reaches the verdict through pipefail.

THE RULES' LITERALS EQUAL THE SCRIPT'S DEADLINE_S. `host-checks.yaml` is plain YAML, so each
NotReporting rule names the deadline twice, and a deadline moved without its rules would page
on every healthy week (M1 convention 1).

EACH CRON NAMES THE CHECK ITS RULES READ, on exactly the hosts that run it.

Run: uv run pytest hosts/tests/host_checks/test_host_maintenance.py
"""

import os
import re

import pytest
from _helpers import K8S_ROLES, REPO, load_defaults
from _host_packages import package, shipped_text
from lib import yaml_fast
from lib.estate import shared_vars
from lib.json_types import as_object
from lib.proc_testing import fake_bin, run, write_exec
from test_aide_check import _textfile

SCRIPT = (
    REPO / "hosts" / "components" / "host-maintenance" / "files" / "host-maintenance.sh"
)
CHECK_LIB = (
    REPO / "hosts" / "components" / "check-lib" / "files" / "homelab-check-lib.sh"
)
RULES = K8S_ROLES / "observability" / "files" / "rules" / "host-checks.yaml"
STALE_ARM = re.compile(r"(?<![<>=!])>(?!=)\s*(\d+)")
# The guard on the absent arm: the series existed in this window, so a never-written file is quiet.
HISTORY = re.compile(r"present_over_time\([^)]*\[(\d+)s\]\)")
WINDOW = re.compile(r"absent_over_time\([^)]*\[(\d+)s\]\)")

EVERY_HOST = {"daniel-box", "daniel-server", "daniel-pi"}
# daniel-box is the one host with fwupd, so it alone ships the firmware-update unit.
JOBS = {
    "apt-autoremove": ("Weekly apt autoremove", "AptAutoremove", EVERY_HOST),
    "dpkg-purge": ("Weekly dpkg purge orphaned configs", "DpkgPurge", EVERY_HOST),
    "firmware-update": ("Weekly firmware update", "FirmwareUpdate", {"daniel-box"}),
}

# `dpkg -l` lists one removed package with its config left behind; `--purge` exits $PURGE_RC.
DPKG_STUB = """\
if [ "$1" = "-l" ]; then
  echo "rc  oldpkg  1.0  amd64  removed package"
  exit 0
fi
echo "purging $*"
exit "${PURGE_RC:-0}"
"""


def _run(tmp_path, job: str, rc: int):
    """Run host-maintenance.sh JOB with its command stubbed to exit `rc`.

    Returns (exit code, the check's textfile series).
    """
    script = write_exec(tmp_path / "host-maintenance.sh", SCRIPT.read_text())
    textfile = tmp_path / "textfile"
    textfile.mkdir()
    stubs = fake_bin(
        tmp_path / "bin",
        **{"apt-get": f"exit {rc}\n"},
        fwupdmgr=f'[ "$1" = refresh ] && exit 0\nexit {rc}\n',
        dpkg=DPKG_STUB,
    )
    result = run(
        [str(script), job],
        env={
            **os.environ,
            "HOMELAB_LIB_DIR": str(CHECK_LIB.parent),
            "TEXTFILE_DIR": str(textfile),
            "PURGE_RC": str(rc),
        },
        stub_bin=stubs,
    )
    return result.returncode, _textfile(tmp_path, job)


def deadline() -> int:
    [found] = re.findall(r"^DEADLINE_S=(\d+)$", SCRIPT.read_text(), re.M)
    return int(found)


@pytest.mark.parametrize(
    ("job", "rc", "success"),
    [
        ("firmware-update", 2, "1"),
        ("firmware-update", 0, "1"),
        ("firmware-update", 1, "0"),
        ("apt-autoremove", 0, "1"),
        ("apt-autoremove", 2, "0"),
        ("dpkg-purge", 0, "1"),
        ("dpkg-purge", 1, "0"),
    ],
)
def test_the_verdict_follows_the_jobs_exit_code(tmp_path, job, rc, success):
    code, series = _run(tmp_path, job, rc)
    assert series["homelab_check_success"] == success
    assert series["homelab_check_deadline_seconds"] == str(deadline())
    assert (code == 0) == (success == "1")


def not_reporting(text: str) -> dict[tuple[str, str], str]:
    """(check, origin) -> expr for every host-maintenance NotReporting rule."""
    doc: dict = as_object(yaml_fast.safe_load(text), "rules")
    [group] = doc["groups"]
    prefixes = {spec[1]: check for check, spec in JOBS.items()}
    found = {}
    for rule in group["rules"]:
        check = prefixes.get(rule["alert"].removesuffix("NotReporting"))
        if check and rule["alert"].endswith("NotReporting"):
            [origin] = re.findall(r'origin="([^"]+)"', rule["expr"])[:1]
            found[(check, origin)] = rule["expr"]
    return found


def literal_problems(rules: dict[tuple[str, str], str], deadline_s: int) -> list[str]:
    """Why the rule set or a rule's deadline literals differ from the script, or nothing.

    The absent arm's history guard must outlast the deadline, or the arm can never fire, and
    must fit inside Prometheus's retention, or the history it reads is already gone.
    """
    expected = {(check, host) for check, spec in JOBS.items() for host in spec[2]}
    problems = [
        f"no NotReporting rule for {key}" for key in sorted(expected - set(rules))
    ]
    problems += [
        f"a NotReporting rule nothing runs: {key}"
        for key in sorted(set(rules) - expected)
    ]
    for (check, origin), expr in sorted(rules.items()):
        if f'check="{check}"' not in expr.split("absent_over_time")[1]:
            problems.append(f"{check} on {origin}: the absent arm reads another check")
        for name, found in (
            ("threshold", STALE_ARM.findall(expr)),
            ("window", WINDOW.findall(expr)),
        ):
            if found != [str(deadline_s)]:
                problems.append(
                    f"{check} on {origin}: {name} reads {found}, DEADLINE_S is {deadline_s}"
                )
        history = [int(s) for s in HISTORY.findall(expr)]
        if len(history) != 1 or not deadline_s < history[0] <= retention_s():
            problems.append(
                f"{check} on {origin}: the history guard reads {history}, not one window "
                f"between DEADLINE_S {deadline_s} and the {retention_s()}s retention"
            )
    return problems


def retention_s() -> int:
    """Prometheus's time retention, `observability_prometheus_retention`, in seconds."""
    defaults = load_defaults(K8S_ROLES / "observability")
    days = re.fullmatch(r"(\d+)d", defaults["observability_prometheus_retention"])
    assert days, (
        "observability_prometheus_retention is no longer a whole number of days"
    )
    return int(days[1]) * 86400


def test_literal_problems_is_clean_on_the_shipped_rules():
    rules = not_reporting(RULES.read_text())
    assert len(rules) == 7
    assert literal_problems(rules, deadline()) == []


def test_literal_problems_is_flagged_on_a_window_that_drifted():
    text = RULES.read_text().replace(
        'check="dpkg-purge",origin="daniel-pi"}[612000s]',
        'check="dpkg-purge",origin="daniel-pi"}[604800s]',
    )
    assert literal_problems(not_reporting(text), deadline()) == [
        "dpkg-purge on daniel-pi: window reads ['604800'], DEADLINE_S is 612000"
    ]


def test_literal_problems_is_flagged_on_a_history_guard_shorter_than_the_deadline():
    text = RULES.read_text().replace(
        'check="firmware-update",origin="daniel-box"}[2419200s]',
        'check="firmware-update",origin="daniel-box"}[600000s]',
    )
    assert literal_problems(not_reporting(text), deadline()) == [
        "firmware-update on daniel-box: the history guard reads [600000], not one window "
        "between DEADLINE_S 612000 and the 2592000s retention"
    ]


def test_literal_problems_is_flagged_on_a_host_with_no_rule():
    rules = not_reporting(RULES.read_text())
    del rules[("apt-autoremove", "daniel-server")]
    assert literal_problems(rules, deadline()) == [
        "no NotReporting rule for ('apt-autoremove', 'daniel-server')"
    ]


def test_each_unit_runs_the_wrapper_with_the_check_its_rules_read():
    for check, (_, _, hosts) in JOBS.items():
        unit = f"/usr/lib/systemd/system/homelab-{check}.service"
        for host in EVERY_HOST:
            shipped = unit in package(host).files
            assert shipped == (host in hosts), (
                f"{host} {'ships' if shipped else 'lacks'} {unit}, but its rules "
                f"{'do not read' if shipped else 'read'} {check}"
            )
            if shipped:
                assert f"\nExecStart=/usr/lib/homelab/host-maintenance {check}\n" in (
                    shipped_text(host, unit)
                ), f"{host}'s {unit} does not run the wrapper with {check}"


@pytest.mark.parametrize(
    ("unit", "hosts"),
    [("homelab-reboot", EVERY_HOST), ("homelab-docker-prune", {"daniel-pi"})],
)
def test_a_missing_ping_key_skips_only_the_ping(unit, hosts):
    """LoadCredential= fails the unit on a missing key file (243/CREDENTIALS); Import does not."""
    path = f"/usr/lib/systemd/system/{unit}.service"
    for host in hosts:
        text = shipped_text(host, path)
        assert "\nImportCredential=healthchecks_ping_key\n" in text, f"{host} {path}"
        assert "LoadCredential=" not in text, f"{host} {path}"


@pytest.mark.parametrize("host", sorted(EVERY_HOST))
def test_the_reboot_fires_at_the_slot_the_mute_derives_from(host):
    """Alertmanager's `weekly-reboot` mute reads the same `weekly_reboot_*` values."""
    values = shared_vars()
    day = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")[
        values["weekly_reboot_weekday"]
    ]
    at = f"{values['weekly_reboot_hour']:02d}:{values['weekly_reboot_minute']:02d}"
    timer = shipped_text(host, "/usr/lib/systemd/system/homelab-reboot.timer")
    assert f"OnCalendar={day} *-*-* {at}:00 {values['weekly_reboot_timezone']}" in timer
    script = shipped_text(host, "/usr/lib/homelab/homelab-reboot")
    assert f"shutdown -r +{values['weekly_reboot_shutdown_delay_minutes']}" in script


@pytest.mark.parametrize(
    ("prune_rc", "suffix", "exit_code"), [(0, "", 0), (1, "/fail", 1)]
)
def test_the_prune_pings_fail_when_it_fails(tmp_path, prune_rc, suffix, exit_code):
    template = (
        REPO / "hosts" / "components" / "pi-docker" / "templates" / "docker-prune.j2"
    )
    script = write_exec(
        tmp_path / "docker-prune",
        template.read_text().replace("{{ inventory_hostname }}", "daniel-pi"),
    )
    creds = tmp_path / "creds"
    creds.mkdir()
    (creds / "healthchecks_ping_key").write_text("KEY")
    pings = tmp_path / "pings"
    stubs = fake_bin(
        tmp_path / "bin",
        docker=f"exit {prune_rc}\n",
        curl=f'echo "$@" >> {pings}\n',
    )
    result = run(
        [str(script)],
        env={**os.environ, "CREDENTIALS_DIRECTORY": str(creds)},
        stub_bin=stubs,
    )
    assert result.returncode == exit_code
    assert pings.read_text().strip().endswith(f"/KEY/daniel-pi-docker-prune{suffix}")
