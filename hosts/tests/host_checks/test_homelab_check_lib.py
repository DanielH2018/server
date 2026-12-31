"""homelab-check-lib.sh: the shared host-check library M6's batch B0 put on every host.

ADR-0026 records the decision. The
library carries `write_check_textfile` (M3's atomic write), `write_listed_check` and
`finish_check` over it, and the three helpers moved from
kuma-push-lib.sh. The check-lib component ships it, and every consumer sources
it with a failing guard instead of skipping silently.
"""

import re

import host_lib
import pytest
from _helpers import REPO
from _shell_render import render_shell_script
from lib.git import tracked_matching
from lib.proc_testing import run
from renderer.renderer_lib.host_checks import CHECK_LIST

LIB = REPO / "hosts/components/check-lib/files/homelab-check-lib.sh"
LIB_PATH = "/usr/lib/homelab/homelab-check-lib.sh"
# The path may be templated, or carry an override such as `"${HOMELAB_LIB_DIR:-…}/…"`.
SOURCE_LINE = re.compile(
    r"(?:^|[\s'])(?:source|\.)\s+\S.*?homelab-check-lib\.sh\"?(?P<rest>.*)$"
)
# Units whose one-line `bash -c` writes the verdict of a run that has ended: a missing library
# leaves the textfile to age, which CheckNotReporting pages.
INLINE_WRITERS = {
    "claude-code/templates/timer-textfile.j2",
    "k3s-host-checks/units/homelab-b2-retention.service.j2",
    "renovate-agent/templates/homelab-renovate-agent.service.j2",
    "worktree-sweep/units/homelab-worktree-sweep.service.j2",
}


def _bash(tmp_path, body, textfile_dir=None):
    """Run `body` with the library sourced and TEXTFILE_DIR pointed at a temp directory."""
    textfile_dir = textfile_dir or tmp_path / "textfile"
    textfile_dir.mkdir(exist_ok=True)
    return run(
        ["bash", "-c", f"source {LIB}\n{body}"],
        env={"TEXTFILE_DIR": str(textfile_dir)},
    )


def test_write_check_textfile_writes_the_four_series_and_detail_lines_atomically(
    tmp_path,
):
    result = _bash(
        tmp_path,
        "write_check_textfile demo 1 1760000000 900 'detail{check=\"demo\"} 7'",
    )
    assert result.returncode == 0, result.stderr
    out = tmp_path / "textfile"
    assert sorted(p.name for p in out.iterdir()) == ["demo.prom"]
    prom = out / "demo.prom"
    assert prom.stat().st_mode & 0o777 == 0o644
    lines = prom.read_text().splitlines()
    assert 'homelab_check_success{check="demo"} 1' in lines
    assert 'homelab_check_last_run_timestamp_seconds{check="demo"} 1760000000' in lines
    assert 'homelab_check_deadline_seconds{check="demo"} 900' in lines
    assert any(
        line.startswith('homelab_check_duration_seconds{check="demo"} ')
        for line in lines
    )
    assert 'detail{check="demo"} 7' in lines


@pytest.mark.parametrize(("success", "written"), [("0", ["dirty", "ci"]), ("1", [])])
def test_only_a_down_verdict_writes_its_causes(tmp_path, success, written):
    result = _bash(
        tmp_path,
        f"CHECK_CAUSES='dirty ci'\nwrite_check_textfile demo {success} 1 900",
    )
    assert result.returncode == 0, result.stderr
    prom = (tmp_path / "textfile" / "demo.prom").read_text()
    assert [
        line for line in prom.splitlines() if line.startswith("homelab_check_detail")
    ] == [f'homelab_check_detail{{check="demo",detail="{c}"}} 1' for c in written]


def test_write_check_textfile_failure_returns_non_zero_and_leaves_no_file(tmp_path):
    missing = tmp_path / "no-such-dir"
    result = run(
        ["bash", "-c", f"source {LIB}\nwrite_check_textfile demo 1 1 1"],
        env={"TEXTFILE_DIR": str(missing)},
    )
    assert result.returncode != 0
    assert not missing.exists()


def test_a_writer_that_cannot_create_a_temp_file_rewrites_its_own_file_in_place(
    tmp_path,
):
    prom = tmp_path / "textfile" / "demo@claude.prom"
    prom.parent.mkdir()
    prom.write_text("stale\n")
    inode = prom.stat().st_ino
    result = _bash(
        tmp_path, "mktemp() { return 1; }\nwrite_check_textfile demo@claude 0 1 900"
    )
    assert result.returncode == 0, result.stderr
    assert prom.stat().st_ino == inode
    assert 'homelab_check_success{check="demo@claude"} 0' in prom.read_text()
    assert "stale" not in prom.read_text()


def test_a_writer_that_can_create_a_temp_file_still_replaces_the_file_whole(tmp_path):
    prom = tmp_path / "textfile" / "demo.prom"
    prom.parent.mkdir()
    prom.write_text("stale\n")
    inode = prom.stat().st_ino
    result = _bash(tmp_path, "write_check_textfile demo 1 1 900")
    assert result.returncode == 0, result.stderr
    assert prom.stat().st_ino != inode


def _listed(tmp_path, deadline: int = 1500) -> str:
    """A check list that holds `demo`, as the `CHECK_LIST` assignment a body starts with."""
    path = tmp_path / "expected-checks.list"
    path.write_text(
        'homelab_check_expected_deadline_seconds{check="demo",severity="warning",'
        f'own_rule="DemoFailed"}} {deadline}\n'
    )
    return f"CHECK_LIST={path}\n"


def test_a_listed_check_takes_its_deadline_from_the_installed_list(tmp_path):
    result = _bash(tmp_path, _listed(tmp_path) + "write_listed_check demo 1 5")
    assert result.returncode == 0, result.stderr
    prom = (tmp_path / "textfile" / "demo.prom").read_text()
    assert 'homelab_check_deadline_seconds{check="demo"} 1500\n' in prom


@pytest.mark.parametrize("check_list", ["listed", "unreadable"])
def test_a_check_with_no_listed_deadline_writes_nothing(tmp_path, check_list):
    listed = _listed(tmp_path)
    if check_list == "unreadable":
        listed = f"CHECK_LIST={tmp_path}/absent\n"
    result = _bash(tmp_path, listed + "write_listed_check dem 1 5")
    assert result.returncode == 1
    assert result.stderr.startswith("no deadline for check dem in ")
    assert list((tmp_path / "textfile").iterdir()) == []


def test_the_shell_and_python_readers_default_to_the_list_the_package_installs():
    assert f':-{CHECK_LIST}}}"' in LIB.read_text()
    assert host_lib.CHECK_LIST == CHECK_LIST


def _finish(tmp_path, call: str):
    """Run a script whose reading is its `down` argument, ending with `call`."""
    script = tmp_path / "check.sh"
    script.write_text(
        f'source {LIB}\necho reading >> "{tmp_path}/readings"\n{_listed(tmp_path)}{call}\n'
    )
    textfile = tmp_path / "textfile"
    textfile.mkdir()
    result = run(
        ["bash", str(script)],
        env={
            "PATH": "/usr/bin:/bin",
            "TEXTFILE_DIR": str(textfile),
            "HOMELAB_RECHECK": "",
            "HOMELAB_RECHECK_S": "0",
        },
    )
    assert result.returncode == 0, result.stderr
    prom = (textfile / "demo.prom").read_text()
    [verdict] = re.findall(r'^homelab_check_success\{check="demo"\} (\d)$', prom, re.M)
    return (tmp_path / "readings").read_text().count("reading"), verdict, prom


@pytest.mark.parametrize(
    ("call", "readings", "verdict"),
    [
        pytest.param("finish_check demo up", 1, "1", id="up"),
        pytest.param("finish_check demo down", 2, "0", id="down-reads-twice"),
        pytest.param("CHECK_ONCE=1 finish_check demo 0", 1, "0", id="once"),
    ],
)
def test_finish_check_takes_the_second_reading_then_writes(
    tmp_path, call, readings, verdict
):
    assert _finish(tmp_path, call)[:2] == (readings, verdict)


def test_finish_check_writes_the_callers_time_and_metric_lines(tmp_path):
    prom = _finish(tmp_path, "CHECK_TS=5 finish_check demo 1 'extra 7'")[2]
    assert 'homelab_check_last_run_timestamp_seconds{check="demo"} 5\n' in prom
    assert prom.endswith("extra 7\n")


def test_a_failed_finish_logs_the_callers_message_and_returns_1(tmp_path):
    call = _listed(tmp_path) + 'CHECK_FAIL_MSG="lost it" finish_check demo up'
    absent = run(
        ["bash", "-c", f"source {LIB}\n{call}"],
        env={"PATH": "/usr/bin:/bin", "TEXTFILE_DIR": str(tmp_path / "absent")},
    )
    assert (absent.returncode, absent.stderr) == (1, "lost it\n")


def test_reachout_verdict_pages_when_the_wan_answers_and_skips_when_it_does_not(
    tmp_path,
):
    # ACCEPT and REJECT halves: a stub curl that succeeds, then one that fails.
    probe = 'reachout_verdict https://a.example\necho "$REACHOUT_STATUS|$REACHOUT_NOTE"'
    answers = _bash(tmp_path, f"curl() {{ return 0; }}\n{probe}")
    refuses = _bash(tmp_path, f"curl() {{ return 7; }}\n{probe}")
    assert answers.stdout == "down|\n"
    assert refuses.stdout == "up|skipped: WAN unreachable — \n"


def _wan_probe(tmp_path, urls, rcs):
    """Run `wan_reachable` with `curl` exiting `rcs` in sequence; return (rc, curl calls, logs).

    The stub records each call in a file, because a cron can call the gate from a command
    substitution, and `return`s because `exit` inside a shell function ends the whole shell.
    """
    calls = tmp_path / "calls"
    calls.write_text("")
    result = _bash(
        tmp_path,
        f"""RCS=({" ".join(str(rc) for rc in rcs)})
curl() {{
  idx=$(wc -l < "{calls}")
  echo x >> "{calls}"
  return "${{RCS[$idx]}}"
}}
wan_reachable {" ".join(urls)}
echo "rc=$?"
""",
    )
    assert result.returncode == 0, result.stderr
    return (
        result.stdout.strip(),
        len(calls.read_text().splitlines()),
        result.stderr.splitlines(),
    )


_TWO_URLS = ["https://a.example", "https://b.example"]


def test_the_second_endpoint_still_answers_for_the_first_providers_own_outage(tmp_path):
    # Requiring both would turn one provider's outage into a skip for a real fault.
    assert _wan_probe(tmp_path, _TWO_URLS, [6, 0]) == ("rc=0", 2, [])


def test_no_endpoints_at_all_disables_the_gate(tmp_path):
    # An empty `wan_probe_urls` must suppress nothing, the direction boot_grace_active fails in.
    assert _wan_probe(tmp_path, [], []) == ("rc=0", 0, [])


# A frozen list, not a glob: a renamed cron or a silently dropped call is the regression this names.
WAN_GATED_CRONS = [
    ("components", "github-checks", "github-ruleset-drift.sh.j2"),
    ("components", "docs-refresh", "docs-refresh.sh.j2"),
]
SENTINEL_URL = "https://sentinel.example"


def _probes_only_the_shared_list(script):
    """True when `script` calls `reachout_verdict`, and every call ends with SENTINEL_URL."""
    # A `command -v reachout_verdict` guard is not a call.
    calls = [
        line.strip()
        for line in script.splitlines()
        if line.lstrip().startswith("reachout_verdict ")
    ]
    return bool(calls) and all(line.endswith(f" {SENTINEL_URL}") for line in calls)


@pytest.mark.parametrize("cron", WAN_GATED_CRONS, ids=lambda cron: cron[2])
def test_every_internet_fetching_cron_probes_the_shared_endpoint_list(
    cron: tuple[str, str, str],
):
    # The URLs are arguments: a cron hardcoding its own pair would probe something the bridge's WAN
    # check never agreed to.
    script = render_shell_script(*cron, {"wan_probe_urls": [SENTINEL_URL]})
    assert _probes_only_the_shared_list(script)


def test_a_cron_with_no_call_or_with_its_own_urls_is_flagged():
    assert _probes_only_the_shared_list(f"reachout_verdict {SENTINEL_URL}\n")
    assert not _probes_only_the_shared_list(f"# reachout_verdict {SENTINEL_URL}\n")
    assert not _probes_only_the_shared_list("reachout_verdict https://a.example\n")


def _library_sources(text: str) -> dict[int, bool]:
    """Each line that sources the library -> whether a missing library ends the script there."""
    lines = text.splitlines()
    return {
        i + 1: "||" in m["rest"] and "exit 1" in "\n".join(lines[i : i + 5])
        for i, line in enumerate(lines)
        if not line.lstrip().startswith("#") and (m := SOURCE_LINE.search(line))
    }


def test_a_source_without_a_failing_guard_is_caught_and_a_guarded_one_is_not():
    for path in (
        LIB_PATH,
        '"${HOMELAB_LIB_DIR:-/usr/lib/homelab}/homelab-check-lib.sh"',
    ):
        guarded = f"source {path} || {{\n  echo missing >&2\n  exit 1\n}}\n"
        assert _library_sources(f"source {path}\n") == {1: False}
        assert _library_sources(guarded) == {1: True}


def test_every_rendered_script_sources_the_library_with_a_failing_guard():
    components = REPO / "hosts" / "components"
    sources = {
        path.relative_to(components).as_posix(): found
        for path in tracked_matching(REPO, "hosts/components/**/*.j2")
        if (found := _library_sources(path.read_text()))
    }
    # A scan that no longer reaches these reads nothing.
    assert {
        "k3s-host-checks/templates/disk-health.sh.j2",
        "k3s-host-checks/templates/longhorn-backup-health.sh.j2",
        "k3s-host-checks/templates/etcd-token-drift.sh.j2",
        "aide-scan/templates/aide-check.sh.j2",
    } <= set(sources)
    unguarded = {name for name, found in sources.items() if not all(found.values())}
    assert unguarded == INLINE_WRITERS, "sourced without `|| exit 1`"
