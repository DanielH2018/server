"""Every host counts its failed system units in a textfile verdict its rules read (#8219).

node-exporter runs without --collector.systemd, so a unit with no OnFailure= hook and no
textfile verdict of its own failed with nothing watching it. `systemd-units-check.sh` in the
host-maintenance component covers every unit at once.

THE VERDICT IS THE COUNT. No failed unit writes success 1; any failed unit, or a systemctl that
cannot list them, writes 0. Only the second fails the check's own unit, so the checker never
lists itself beside the unit it found.

Run: uv run pytest hosts/tests/host_checks/test_systemd_units_check.py
"""

import re

import pytest
from _host_check_run import deadline, run_host_check
from _host_packages import HOSTS, package
from _shell_render import rendered_shell_text

SCRIPT = rendered_shell_text(
    "components", "host-maintenance", "systemd-units-check.sh.j2"
)
TIMER = "/usr/lib/systemd/system/homelab-systemd-units.timer"

TWO_FAILED = """\
homelab-claude-pipeline-timeline.service loaded failed failed Claude pipeline timeline
nut-monitor.service                      loaded failed failed Network UPS Tools monitor
"""


def _run(
    tmp_path, listed: str, rc: int = 0, shown: dict[str, str] | None = None
) -> tuple[int, str, dict[str, str]]:
    """Run the check with `systemctl list-units` printing `listed` and exiting `rc`.

    The stub's `show` verb prints `shown[unit]` for the last argument, and nothing for a unit
    `shown` lacks.
    """
    (tmp_path / "listed").write_text(listed)
    show_dir = tmp_path / "show"
    show_dir.mkdir(exist_ok=True)
    (tmp_path / "state").mkdir(exist_ok=True)
    for unit, props in (shown or {}).items():
        (show_dir / unit).write_text(props)
    systemctl = (
        f'if [ "$1" = show ]; then for u; do :; done; cat "{show_dir}/$u" 2>/dev/null; exit 0; fi\n'
        f'cat "{tmp_path / "listed"}"\nexit {rc}\n'
    )
    return run_host_check(
        tmp_path,
        SCRIPT,
        "systemd-units",
        {"systemctl": systemctl},
        STATE_DIRECTORY=str(tmp_path / "state"),
    )


def test_no_failed_unit_writes_success_1(tmp_path):
    code, _, series = _run(tmp_path, "")
    assert (code, series["homelab_check_success"]) == (0, "1")
    assert series["homelab_systemd_failed_units"] == "0"
    assert series["homelab_check_deadline_seconds"] == deadline(SCRIPT)
    # A series with an empty unit name would page SystemdUnitsFailed for no unit.
    assert _unit_series(tmp_path) == []


def test_a_failed_unit_writes_success_0_with_the_count(tmp_path):
    code, out, series = _run(tmp_path, TWO_FAILED)
    assert (code, series["homelab_check_success"]) == (0, "0")
    assert series["homelab_systemd_failed_units"] == "2"
    assert "homelab-claude-pipeline-timeline.service nut-monitor.service" in out


def _unit_series(tmp_path) -> list[str]:
    prom = (tmp_path / "textfile" / "systemd-units.prom").read_text()
    return re.findall(r"^homelab_systemd_unit_failed\{.*\} 1$", prom, re.M)


def test_each_failed_unit_writes_a_series_naming_it(tmp_path):
    _run(tmp_path, TWO_FAILED)
    assert _unit_series(tmp_path) == [
        'homelab_systemd_unit_failed{check="systemd-units",unit="homelab-claude-pipeline-timeline.service"} 1',
        'homelab_systemd_unit_failed{check="systemd-units",unit="nut-monitor.service"} 1',
    ]


def test_a_unit_name_with_a_systemd_escape_is_escaped_for_the_text_format(tmp_path):
    _run(
        tmp_path,
        "systemd-fsck@dev-disk-by\\x2duuid-1.service loaded failed failed fsck\n",
    )
    assert _unit_series(tmp_path) == [
        'homelab_systemd_unit_failed{check="systemd-units",unit="systemd-fsck@dev-disk-by\\\\x2duuid-1.service"} 1'
    ]


HOOKED = "homelab-builder.service"
HOOK = f"homelab-alert@{HOOKED}.service"
FAILED_AT = 5_000_000


def _hooked_unit(on_failure: str = HOOK, failed_at: int = FAILED_AT) -> str:
    return f"OnFailure={on_failure}\nInactiveEnterTimestampMonotonic={failed_at}\n"


def _hook(state: str, result: str, inactive_since: int) -> str:
    return (
        f"ActiveState={state}\nResult={result}\n"
        f"InactiveEnterTimestampMonotonic={inactive_since}\n"
    )


OWN_HOOK = "homelab-builder-alert.service"


def test_a_hook_skipped_after_the_failure_counts_as_a_page(tmp_path):
    """The hook skips itself when its page is already out, so its unit reads exec-condition."""
    skipped = _hook("inactive", "exec-condition", FAILED_AT + 1)
    shown = {HOOKED: _hooked_unit(OWN_HOOK), OWN_HOOK: skipped}
    _run(tmp_path, f"{HOOKED} loaded failed failed builder\n", shown=shown)
    [series] = _unit_series(tmp_path)
    assert ',paged_by="homelab-alert"' in series


@pytest.mark.parametrize(
    "shown",
    [
        pytest.param(
            {HOOKED: _hooked_unit(), HOOK: _hook("activating", "exit-code", 0)},
            id="hook-still-retrying",
        ),
        pytest.param(
            {HOOKED: _hooked_unit(), HOOK: _hook("inactive", "success", 0)},
            id="hook-never-ran",
        ),
        pytest.param(
            {HOOKED: _hooked_unit(), HOOK: _hook("inactive", "success", FAILED_AT - 1)},
            id="hook-delivered-for-an-earlier-failure",
        ),
        pytest.param(
            {
                HOOKED: _hooked_unit("wd_keepalive.service"),
                "wd_keepalive.service": _hook("inactive", "success", FAILED_AT + 1),
            },
            id="on-failure-names-another-unit",
        ),
        pytest.param(
            {
                HOOKED: _hooked_unit(OWN_HOOK),
                OWN_HOOK: _hook("inactive", "exec-condition", FAILED_AT - 1),
            },
            id="own-hook-skipped-before-the-failure",
        ),
    ],
)
def test_a_unit_without_a_delivered_hook_page_carries_no_paged_by(tmp_path, shown):
    _run(tmp_path, f"{HOOKED} loaded failed failed builder\n", shown=shown)
    assert _unit_series(tmp_path) == [
        f'homelab_systemd_unit_failed{{check="systemd-units",unit="{HOOKED}"}} 1'
    ]


SHIPPED_PAGERS = frozenset(
    {
        "homelab-alert@%n.service",
        "homelab-retry@%n.service",
        "homelab-claude-rc-alert.service",
        "homelab-claude-triage-poll-alert.service",
    }
)


def test_every_on_failure_hook_a_host_ships_is_a_page_the_check_reads(tmp_path):
    hooks = {
        hook
        for host in HOSTS
        for path, (data, *_) in package(host).files.items()
        if path.startswith("/usr/lib/systemd/system/")
        for line in re.findall(r"^OnFailure=(.+)$", data.decode(errors="replace"), re.M)
        for hook in line.split()
    }
    assert SHIPPED_PAGERS <= hooks
    unread = []
    for n, hook in enumerate(sorted(hooks)):
        resolved = hook.replace("%n", HOOKED)
        run_dir = tmp_path / str(n)
        run_dir.mkdir()
        shown = {
            HOOKED: _hooked_unit(resolved),
            # A homelab-retry@ instance pages through the homelab-alert@ instance it starts.
            resolved.replace("homelab-retry@", "homelab-alert@"): _hook(
                "inactive", "success", FAILED_AT + 1
            ),
        }
        _run(run_dir, f"{HOOKED} loaded failed failed builder\n", shown=shown)
        if "paged_by" not in "".join(_unit_series(run_dir)):
            unread.append(hook)
    assert unread == [], (
        "SystemdUnitsFailed pages a second time beside these OnFailure= hooks: "
        "name a homelab-alert@ instance, or the homelab-<name>-alert.service shape"
    )


RETRYING = _hook("activating", "exit-code", 0)
DELIVERED = _hook("inactive", "success", FAILED_AT + 1)


@pytest.mark.parametrize(
    ("first", "then", "paged_by"),
    [
        pytest.param(RETRYING, DELIVERED, "", id="late-delivery-adds-no-label"),
        pytest.param(
            DELIVERED,
            RETRYING,
            ',paged_by="homelab-alert"',
            id="label-outlives-a-retry",
        ),
    ],
)
def test_a_unit_still_failed_keeps_the_label_set_of_the_run_that_found_it(
    tmp_path, first, then, paged_by
):
    listed = f"{HOOKED} loaded failed failed builder\n"
    _run(tmp_path, listed, shown={HOOKED: _hooked_unit(), HOOK: first})
    _run(tmp_path, listed, shown={HOOKED: _hooked_unit(), HOOK: then})
    assert _unit_series(tmp_path) == [
        f'homelab_systemd_unit_failed{{check="systemd-units",unit="{HOOKED}"{paged_by}}} 1'
    ]


def test_a_unit_that_fails_again_gets_a_new_decision(tmp_path):
    listed = f"{HOOKED} loaded failed failed builder\n"
    _run(tmp_path, listed, shown={HOOKED: _hooked_unit(), HOOK: DELIVERED})
    refailed = _hooked_unit(failed_at=FAILED_AT + 10)
    _run(tmp_path, listed, shown={HOOKED: refailed, HOOK: DELIVERED})
    assert _unit_series(tmp_path) == [
        f'homelab_systemd_unit_failed{{check="systemd-units",unit="{HOOKED}"}} 1'
    ]


def test_a_decision_from_another_boot_is_not_copied(tmp_path):
    for name, text in [
        ("state/paged-by", f"another-boot:{FAILED_AT} paged {HOOKED}\n"),
        (
            "textfile/systemd-units.prom",
            f'homelab_systemd_unit_failed{{check="systemd-units",unit="{HOOKED}",paged_by="homelab-alert"}} 1\n',
        ),
    ]:
        (tmp_path / name).parent.mkdir()
        (tmp_path / name).write_text(text)
    _run(
        tmp_path,
        f"{HOOKED} loaded failed failed builder\n",
        shown={HOOKED: _hooked_unit(), HOOK: RETRYING},
    )
    assert _unit_series(tmp_path) == [
        f'homelab_systemd_unit_failed{{check="systemd-units",unit="{HOOKED}"}} 1'
    ]


def test_a_systemctl_that_cannot_list_writes_success_0(tmp_path):
    code, _, series = _run(tmp_path, "Failed to connect to bus", rc=1)
    assert (code, series["homelab_check_success"]) == (0, "0")
