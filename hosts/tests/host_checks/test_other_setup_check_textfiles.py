"""The B4 producers write a homelab_check_* textfile (M6 batch B4).

ADR-0026 records the decision. The UPS secondary watchdog, the
mkv attachment repair's heartbeat, the etcd restore drill with its egress-fence leg, daniel-box's weekly
list-only etcd drill, and the renovate notifier and agent each write `<check>.prom` through homelab-check-lib.sh, which the rules in
`other-setup-checks.yaml` and `HostCheckOverdue` read. Each case runs the rendered script, or the rendered function or
unit line that writes the verdict, against the REAL library from the role tree: a CI runner has
no /usr/lib/homelab/homelab-check-lib.sh, and daniel-box does, so a case that ran the script as-is
would pass here and fail there. `uv`, `upsc`, `systemctl` and `date` are stubs.

Each case pins that the file carries success 1 for an up verdict and 0 for a down one, the
stamped time and the rendered deadline.

The rule literals are pinned to the rendered deadlines in test_rule_deadline_literals.py.

Run: uv run pytest hosts/tests/host_checks/test_other_setup_check_textfiles.py
"""

import re
import shlex

import pytest
from _helpers import REPO
from _setup_render import render_component_text
from _shell_render import render_shell_script
from lib.proc_testing import fake_bin, path_with, run, write_exec
from renderer.renderer_lib import host as host_mode

CHECK_LIB = (
    REPO / "hosts" / "components" / "check-lib" / "files" / "homelab-check-lib.sh"
)
CHECK_LIB_PATH = "/usr/lib/homelab/homelab-check-lib.sh"
EPOCH = 1760000000
OVERRIDES = {
    "domain": "example.test",
    "k3s_metallb_ingress_vip": "10.0.0.240",
    "sys_user": "ubuntu",
}


def _series(textfile_dir, check) -> dict[str, str]:
    """`name{labels}` -> value for every sample line in `<check>.prom`."""
    lines = (textfile_dir / f"{check}.prom").read_text().splitlines()
    return dict(line.rsplit(" ", 1) for line in lines if not line.startswith("#"))


def _value(textfile_dir, check, metric) -> str:
    return _series(textfile_dir, check)[f'{metric}{{check="{check}"}}']


def _logged(tmp_path) -> str:
    logged = tmp_path / "logged"
    return logged.read_text() if logged.exists() else ""


def _env(tmp_path, check, stubs=None):
    """(textfile dir, the environment and stub directory a case runs under)."""
    textfile_dir = tmp_path / "textfile"
    textfile_dir.mkdir(exist_ok=True)
    bin_dir = fake_bin(
        tmp_path / "bin",
        date=f"echo {EPOCH}\n",
        **(stubs or {}),
    )
    env = {
        "TEXTFILE_DIR": str(textfile_dir),
        "CHECK_UNDER_TEST": check,
        "PATH": path_with(bin_dir),
    }
    return textfile_dir, env


PACKAGED_UPSMON = "/var/lib/homelab-secrets/etc/nut/upsmon.conf"


def _run_ups(tmp_path, unit_state="active"):
    body = render_shell_script(
        "components", "nut-secondary", "ups-secondary-health.sh.j2", OVERRIDES
    )
    upsmon = tmp_path / "upsmon.conf"
    upsmon.write_text("MONITOR ups@10.43.0.9 1 user pw secondary\n")
    for literal in (CHECK_LIB_PATH, PACKAGED_UPSMON):
        assert literal in body, (
            f"ups-secondary-health.sh no longer references {literal}"
        )
    body = body.replace(CHECK_LIB_PATH, str(CHECK_LIB)).replace(
        PACKAGED_UPSMON, str(upsmon)
    )
    textfile_dir, env = _env(
        tmp_path,
        "ups-secondary-health",
        stubs={"systemctl": f"echo {unit_state}\n", "upsc": "echo OL\n"},
    )
    result = run(
        ["bash", str(write_exec(tmp_path / "ups.sh", body))], env=env, check=True
    )
    (tmp_path / "logged").write_text(result.stderr)
    return textfile_dir


def test_an_up_ups_verdict_is_written_with_the_deadline(tmp_path):
    textfile_dir = _run_ups(tmp_path)

    check = "ups-secondary-health"
    assert _value(textfile_dir, check, "homelab_check_success") == "1"
    assert _value(
        textfile_dir, check, "homelab_check_last_run_timestamp_seconds"
    ) == str(EPOCH)
    # nut_host_watchdog_interval_minutes (10) x 2 periods + 300.
    assert _value(textfile_dir, check, "homelab_check_deadline_seconds") == "1500"


def test_a_down_ups_verdict_writes_zero_and_logs_its_status_line(tmp_path):
    textfile_dir = _run_ups(tmp_path, unit_state="inactive")

    assert _value(textfile_dir, "ups-secondary-health", "homelab_check_success") == "0"
    assert "status=down nut-monitor is inactive" in _logged(tmp_path)


def _run_mkv_health(tmp_path, reader):
    """Run the heartbeat with `reader`, a stub body, in place of uv and state_push.py."""
    body = render_shell_script(
        "components",
        "mkv-attachment-repair",
        "mkv-attachment-repair-health.sh.j2",
        OVERRIDES,
    )
    uv = tmp_path / "uv"
    write_exec(uv, reader)
    for literal in (CHECK_LIB_PATH, "/usr/bin/uv"):
        assert literal in body, (
            f"mkv-attachment-repair-health.sh no longer references {literal}"
        )
    body = body.replace(CHECK_LIB_PATH, str(CHECK_LIB)).replace("/usr/bin/uv", str(uv))
    textfile_dir, env = _env(tmp_path, "unused")
    result = run(
        ["bash", str(write_exec(tmp_path / "mkv.sh", body))], env=env, check=True
    )
    (tmp_path / "logged").write_text(result.stderr)
    return textfile_dir


@pytest.mark.parametrize(
    ("reader", "success", "status_line"),
    [
        ("printf 'up\\tmkv ok\\n'\n", "1", "status=up mkv attachment repair: mkv ok"),
        (
            "printf 'down\\t1 FAILED\\n'\n",
            "0",
            "status=down mkv attachment repair: 1 FAILED",
        ),
        (
            "true\n",
            "0",
            "status=down mkv attachment repair: mkv attachment repair reader produced no output",
        ),
    ],
    ids=["up", "down", "silent"],
)
def test_the_mkv_repair_state_becomes_a_verdict_and_a_status_line(
    tmp_path, reader, success, status_line
):
    textfile_dir = _run_mkv_health(tmp_path, reader)

    check = "mkv-attachment-repair"
    assert _value(textfile_dir, check, "homelab_check_success") == success
    # mkv_attachment_repair_health_cron_minute (*/10) x 2 periods + 300.
    assert _value(textfile_dir, check, "homelab_check_deadline_seconds") == "1500"
    assert status_line in _logged(tmp_path)


# etcd-restore-drill-vm.sh: the two report functions


def _run_drill_functions(tmp_path, calls, *, writable=True):
    """Run `calls` over the rendered reporting functions, lifted out of the orchestrator.

    The orchestrator still reports through `logger`, so a stub records each call.
    `writable=False` removes the textfile directory first. Returns (exit code, that directory).
    """
    body = render_shell_script(
        "components", "hypervisor", "etcd-restore-drill-vm.sh.j2", OVERRIDES
    )
    lifted = []
    for name in ("write_verdict", "report", "report_fence", "fail"):
        match = re.search(rf"^{name}\(\) \{{\n.*?^\}}$", body, re.M | re.S)
        assert match, (
            f"{name}() is gone from etcd-restore-drill-vm.sh.j2; this module lifts it"
        )
        lifted.append(match.group(0))
    constants = []
    for name in ("CHECK_DRILL", "CHECK_FENCE", "DEADLINE_S", "TAG"):
        [constant] = re.findall(rf"^{name}=.*$", body, re.M)
        constants.append(constant)
    textfile_dir, env = _env(
        tmp_path, "unused", stubs={"logger": 'echo "$@" >> "$LOGGED"\n'}
    )
    env["LOGGED"] = str(tmp_path / "logged")
    driver = (
        "set -uo pipefail\n"
        f"source {CHECK_LIB}\n"
        + "\n".join(constants)
        + "\nRUN_ID=r1\nlog() { :; }\n"
        + "\n".join(lifted)
        + f"\n{calls}\n"
    )
    if not writable:
        textfile_dir.rmdir()
    result = run(["bash", str(write_exec(tmp_path / "drill.sh", driver))], env=env)
    return result.returncode, textfile_dir


def test_the_drill_and_its_fence_leg_write_separate_verdicts(tmp_path):
    code, textfile_dir = _run_drill_functions(
        tmp_path, "report down 'drill failed'\nreport_fence up 'fence holds'"
    )
    assert code == 0

    logged = _logged(tmp_path)
    assert "status=down run=r1 drill failed" in logged
    assert "fence=up run=r1 fence holds" in logged
    assert _value(textfile_dir, "etcd-restore-drill-vm", "homelab_check_success") == "0"
    assert (
        _value(textfile_dir, "etcd-restore-drill-egress-fence", "homelab_check_success")
        == "1"
    )
    for check in ("etcd-restore-drill-vm", "etcd-restore-drill-egress-fence"):
        # etcd_drill_full_deadline_s: the monthly cadence plus four days of slack.
        assert (
            _value(textfile_dir, check, "homelab_check_deadline_seconds") == "3024000"
        )
        assert _value(
            textfile_dir, check, "homelab_check_last_run_timestamp_seconds"
        ) == str(EPOCH)


@pytest.mark.parametrize(
    ("rehearse", "writable", "code"), [(0, True, 0), (0, False, 1), (1, True, 1)]
)
def test_a_failed_drill_fails_the_run_only_without_a_verdict(
    tmp_path, rehearse, writable, code
):
    """A rehearsal writes no verdict, so its exit code is the one result it has."""
    got, textfile_dir = _run_drill_functions(
        tmp_path, f"REHEARSE={rehearse}\nfail 'no guest'", writable=writable
    )
    assert got == code
    written = (textfile_dir / "etcd-restore-drill-vm.prom").exists()
    assert written == (writable and not rehearse)


LIST_ONLY_UNIT = "/usr/lib/systemd/system/homelab-etcd-restore-drill.service"


def _run_list_only_verdict(tmp_path, exit_code, exit_status, *, writable=True):
    """Run daniel-box's drill unit's ExecStopPost line as systemd would after the drill's exit.

    ExecStart='s `-` makes SERVICE_RESULT read success whatever the drill did. Returns (exit
    code, the textfile directory); `writable=False` removes that directory first.
    """
    unit = host_mode.render_host("daniel-box").files[LIST_ONLY_UNIT][0].decode()
    assert "\nExecStart=-/usr/lib/homelab/etcd-restore-drill " in unit
    [line] = [raw for raw in unit.splitlines() if raw.startswith("ExecStopPost=")]
    argv = shlex.split(
        line.removeprefix("ExecStopPost=").replace("%%", "%").replace("$$", "$")
    )
    assert argv[:2] == ["/bin/bash", "-c"] and CHECK_LIB_PATH in argv[2]
    textfile_dir, env = _env(tmp_path, "etcd-restore-drill-list-only")
    env |= {
        "SERVICE_RESULT": "success",
        "EXIT_CODE": exit_code,
        "EXIT_STATUS": exit_status,
    }
    if not writable:
        textfile_dir.rmdir()
    result = run([*argv[:2], argv[2].replace(CHECK_LIB_PATH, str(CHECK_LIB))], env=env)
    return result.returncode, textfile_dir


@pytest.mark.parametrize(
    ("exit_code", "exit_status", "success"),
    [("exited", "0", "1"), ("exited", "1", "0"), ("killed", "TERM", "0")],
)
def test_the_list_only_drill_unit_writes_its_result_as_the_verdict(
    tmp_path, exit_code, exit_status, success
):
    check = "etcd-restore-drill-list-only"
    code, textfile_dir = _run_list_only_verdict(tmp_path, exit_code, exit_status)

    assert code == 0
    assert _value(textfile_dir, check, "homelab_check_success") == success
    assert _value(
        textfile_dir, check, "homelab_check_last_run_timestamp_seconds"
    ) == str(EPOCH)
    # One weekly cadence plus a day.
    assert _value(textfile_dir, check, "homelab_check_deadline_seconds") == "691200"


def test_a_list_only_verdict_that_cannot_be_written_fails_the_unit(tmp_path):
    code, _ = _run_list_only_verdict(tmp_path, "exited", "0", writable=False)
    assert code == 1


def _run_seed(tmp_path, stamp=None):
    """Run the rendered seed script with `stamp` as last-success-list-only, or no stamp."""
    body = render_shell_script(
        "components", "k3s-host-checks", "etcd-restore-drill-seed.sh.j2", OVERRIDES
    )
    assert CHECK_LIB_PATH in body
    stamp_dir = tmp_path / "stamps"
    stamp_dir.mkdir()
    if stamp is not None:
        (stamp_dir / "last-success-list-only").write_text(stamp)
    textfile_dir, env = _env(tmp_path, "etcd-restore-drill-list-only")
    env["STAMP_DIR"] = str(stamp_dir)
    script = write_exec(
        tmp_path / "seed.sh", body.replace(CHECK_LIB_PATH, str(CHECK_LIB))
    )
    result = run(["bash", str(script)], env=env, check=True)
    (tmp_path / "logged").write_text(result.stderr)
    return textfile_dir


def test_the_seed_writes_the_last_passs_epoch_as_an_up_verdict(tmp_path):
    check = "etcd-restore-drill-list-only"
    textfile_dir = _run_seed(
        tmp_path, "mode=list-only\nsnapshot=s\nutc=x\nepoch=1759000000\n"
    )

    assert _value(textfile_dir, check, "homelab_check_success") == "1"
    assert (
        _value(textfile_dir, check, "homelab_check_last_run_timestamp_seconds")
        == "1759000000"
    )
    assert _value(textfile_dir, check, "homelab_check_deadline_seconds") == "691200"


def test_the_seed_never_replaces_a_verdict_the_drill_wrote(tmp_path):
    textfile_dir = tmp_path / "textfile"
    textfile_dir.mkdir()
    written = textfile_dir / "etcd-restore-drill-list-only.prom"
    written.write_text("drill verdict\n")

    _run_seed(tmp_path, "epoch=1759000000\n")

    assert written.read_text() == "drill verdict\n"


def test_the_seed_writes_nothing_when_no_pass_was_stamped(tmp_path):
    textfile_dir = _run_seed(tmp_path)

    assert not list(textfile_dir.iterdir())
    assert "no list-only pass stamped" in _logged(tmp_path)


UNITS = {
    "renovate-notify": ("renovate-notify", "homelab-renovate-notify.service.j2", {}),
    "renovate-agent": ("renovate-agent", "homelab-renovate-agent.service.j2", {}),
}


PINNED_ENV = ["/usr/bin/env", "-i", "PATH=/usr/bin:/bin"]


def _textfile_argv(unit_text) -> list[str]:
    """The unit's textfile ExecStartPost as an argv, with the `+` and systemd's `%%` undone."""
    [line] = [
        raw
        for raw in unit_text.splitlines()
        if raw.startswith("ExecStartPost=+") and "write_check_textfile" in raw
    ]
    return shlex.split(line.removeprefix("ExecStartPost=+").replace("%%", "%"))


def _run_unit_line(tmp_path, check, lib, bin_dir_env):
    """Run the unit's textfile line with `lib` as the check library and stubs ahead of PATH."""
    role, template, overrides = UNITS[check]
    argv = _textfile_argv(render_component_text(role, template, overrides))
    # The pin is what keeps the agent's user-writable ~/.local/bin out of a root command.
    assert argv[:3] == PINNED_ENV
    assert argv[3:5] == ["/bin/bash", "-c"]
    stubs = bin_dir_env["PATH"].split(":", 1)[0]
    # `env -i` clears the case's environment too, so the stubs and the temp paths ride as arguments.
    argv = [
        *argv[:2],
        f"PATH={stubs}:/usr/bin:/bin",
        f"TEXTFILE_DIR={bin_dir_env['TEXTFILE_DIR']}",
        *argv[3:-1],
        argv[-1].replace(CHECK_LIB_PATH, str(lib)),
    ]
    return run(argv, env=bin_dir_env)


@pytest.mark.parametrize("check", sorted(UNITS))
def test_a_renovate_unit_writes_success_one_with_its_tiles_deadline(tmp_path, check):
    textfile_dir, env = _env(tmp_path, check)

    done = _run_unit_line(tmp_path, check, CHECK_LIB, env)

    assert done.returncode == 0
    assert _value(textfile_dir, check, "homelab_check_success") == "1"
    assert _value(
        textfile_dir, check, "homelab_check_last_run_timestamp_seconds"
    ) == str(EPOCH)
    assert _value(textfile_dir, check, "homelab_check_deadline_seconds") == (
        "129600" if check == "renovate-notify" else "100800"
    )


@pytest.mark.parametrize("check", sorted(UNITS))
def test_a_missing_library_logs_and_exits_zero_so_the_unit_never_fails_over_telemetry(
    tmp_path, check
):
    textfile_dir, env = _env(tmp_path, check)

    done = _run_unit_line(tmp_path, check, tmp_path / "absent.sh", env)

    assert done.returncode == 0
    assert "textfile write failed" in done.stderr
    assert not list(textfile_dir.iterdir())


@pytest.mark.parametrize("check", sorted(UNITS))
def test_a_renovate_units_only_post_step_is_its_textfile_write(check):
    """M6 batch B4's Cutover-1a dropped the Kuma beat, so the textfile write stands alone.

    A second `ExecStartPost` that curls a deleted tile's token would fail the unit with a 404
    on every run and page through `OnFailure`.
    """
    role, template, overrides = UNITS[check]
    unit = render_component_text(role, template, overrides)
    posts = [line for line in unit.splitlines() if line.startswith("ExecStartPost=")]

    assert len(posts) == 1
    assert "write_check_textfile" in posts[0] and "curl" not in posts[0]
