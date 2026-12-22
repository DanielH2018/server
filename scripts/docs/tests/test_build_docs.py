"""build_docs must degrade rather than abort.

One failing generator leaves one stale page. One failing generator that aborts the
run leaves every page stale, and the site build never happens at all.

Run: uv run pytest scripts/docs/tests/test_build_docs.py
"""

import importlib.util
import subprocess
import time
from pathlib import Path

import json

from docs import build_docs


def _fail_on_service_catalog(monkeypatch, calls=None):
    """Stand in for the driver: every generator succeeds except service_catalog.py."""

    def fake_run_one(argv, out):
        if calls is not None:
            calls.append(argv)
        return 1 if "service_catalog.py" in argv[0] else 0

    monkeypatch.setattr(build_docs, "run_one", fake_run_one)


def test_a_failing_generator_does_not_stop_the_others(monkeypatch):
    calls: list[list[str]] = []
    _fail_on_service_catalog(monkeypatch, calls)
    build_docs.run_generators()

    ran = " ".join(" ".join(c) for c in calls)
    assert "critical_memory.py" in ran, (
        "a later generator was skipped after an earlier failure"
    )


def test_run_generators_reports_which_failed(monkeypatch):
    _fail_on_service_catalog(monkeypatch)
    failed = build_docs.run_generators()
    assert len(failed) == 1
    assert "service_catalog.py" in failed[0]


def test_a_generator_that_raises_is_one_failure_not_an_aborted_run():
    """The reject half of the in-process driver.

    A subprocess could only fail by exiting non-zero. An imported generator can raise, and
    an uncaught exception would abort every generator after it -- a failure mode process
    isolation made impossible.
    """

    def boom():
        raise RuntimeError("boom")

    assert build_docs.guarded("scripts/docs/x.py", boom) == 1


def test_a_generator_that_exits_is_one_failure_not_an_aborted_run():
    """`SystemExit` is not an `Exception`, so it needs its own arm.

    A module-level `raise SystemExit` or an argparse rejection unwinds straight through a
    bare `except Exception` and takes the other eleven generators with it.
    """

    def bail():
        raise SystemExit(2)

    assert build_docs.guarded("scripts/docs/x.py", bail) == 2


def test_a_generator_that_exits_with_a_message_is_still_one_failure():
    """`sys.exit("boom")` gives a string exit code, which `int()` would choke on.

    The choke happens inside the handler that exists to contain the failure, so it escapes
    `guarded` and takes the remaining generators with it.
    """

    def bail():
        raise SystemExit("no readable kubeconfig")

    assert build_docs.guarded("scripts/docs/x.py", bail) == 1


def test_a_generator_that_overruns_its_timeout_is_one_failure():
    """The reject half of the SIGALRM guard.

    `reference/critical_memory.py` reaches the network. Without a deadline a hung read holds
    the git-tree lock the docs cron takes for its whole life.
    """
    assert (
        build_docs.guarded("scripts/docs/x.py", lambda: time.sleep(5), timeout=1) == 1
    )


def test_a_generator_inside_its_timeout_is_untouched():
    """The accept half: the deadline must not fire on a generator that finishes."""
    assert build_docs.guarded("scripts/docs/x.py", lambda: 0, timeout=5) == 0


def test_a_generator_that_succeeds_keeps_its_exit_code():
    """The accept half: the guard must not turn a clean run into a failure."""
    assert build_docs.guarded("scripts/docs/x.py", lambda: 0) == 0


def test_each_generator_is_told_an_absolute_output_path():
    """`cwd=REPO` went away with the subprocess; the relative paths must not follow it."""
    argv = build_docs._absolute_out(
        ["scripts/docs/reference/hosts.py", "--out", "docs/reference/hosts.md"],
        "docs/reference/hosts.md",
    )
    assert argv[-1] == str(build_docs.REPO / "docs/reference/hosts.md")


def test_every_generator_resolves_to_an_importable_module():
    """The driver derives the module from the path; a moved generator must fail HERE.

    Without this the failure surfaces as a stale page twelve hours later, reported by
    nothing but the freshness table.
    """
    for argv, _out in build_docs.GENERATORS:
        module = build_docs._module_name(argv[0])
        assert importlib.util.find_spec(module) is not None, f"{argv[0]} -> {module}"
        assert module.count(".") >= 1


def test_main_exits_nonzero_when_a_generator_failed(monkeypatch):
    monkeypatch.setattr(
        build_docs, "run_generators", lambda: ["scripts/docs/service_catalog.py"]
    )
    monkeypatch.setattr(
        build_docs, "build_site", lambda site_dir, generators="ok": True
    )
    assert build_docs.main(["--site-dir", "/tmp/x"]) == 2


def test_main_builds_the_site_even_when_a_generator_failed(monkeypatch):
    """The stale-page-beats-no-page rule, asserted."""
    built: list[str] = []
    monkeypatch.setattr(
        build_docs, "run_generators", lambda: ["scripts/docs/service_catalog.py"]
    )
    monkeypatch.setattr(
        build_docs,
        "build_site",
        lambda site_dir, generators="ok": built.append(site_dir) or True,
    )
    build_docs.main(["--site-dir", "/tmp/x"])
    assert built == ["/tmp/x"]


def test_main_exits_nonzero_when_the_site_build_failed(monkeypatch):
    monkeypatch.setattr(build_docs, "run_generators", lambda: [])
    monkeypatch.setattr(
        build_docs, "build_site", lambda site_dir, generators="ok": False
    )
    assert build_docs.main(["--site-dir", "/tmp/x"]) == 3


def test_skip_generators_runs_none(monkeypatch):
    """The unlanded-PR path in docs-refresh.sh depends on this.

    While a previous run's PR is open, the cron rebuilds the site without regenerating
    anything, or it would regenerate the same diff and publish a duplicate.
    """
    ran: list[str] = []
    monkeypatch.setattr(build_docs, "run_generators", lambda: ran.append("x") or [])
    monkeypatch.setattr(
        build_docs, "build_site", lambda site_dir, generators="ok": True
    )
    build_docs.main(["--site-dir", "/tmp/x", "--skip-generators"])
    assert ran == []


def test_every_generator_output_lands_under_docs():
    """A generator writing outside docs/ would escape the hand-edit hook."""
    for _argv, out in build_docs.GENERATORS:
        assert out.startswith("docs/"), f"{out} is outside docs/"


def test_a_failed_build_leaves_the_previous_site_in_place(tmp_path, monkeypatch):
    """The pod serves this directory. A failed build must not empty it.

    mkdocs cleans its --site-dir before writing, so building straight into the served
    path would blank the site on every failure and for several seconds on every
    success.
    """
    final = tmp_path / "site"
    final.mkdir()
    (final / "index.html").write_text("previous")

    def fake_run(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 1, "", "build error")

    monkeypatch.setattr(build_docs.subprocess, "run", fake_run)
    assert build_docs.build_site(str(final)) is False
    assert (final / "index.html").read_text() == "previous"


MKDOCS_OUTPUT = (
    "INFO    -  Cleaning site directory\n"
    + "INFO    -  Building page\n" * 50
    + "WARNING -  Doc file 'a.md' contains a link 'b.md', but the target is not found\n"
    "ERROR   -  Config value 'nav': a page is missing\n"
    "Aborted with 2 warnings in strict mode!\n"
)


def test_a_failed_build_prints_the_deciding_lines_and_the_path_of_the_full_log(
    tmp_path, capsys
):
    log = tmp_path / "mkdocs.log"
    build_docs.report_failed_build(MKDOCS_OUTPUT, 1, log)
    err = capsys.readouterr().err
    assert "WARNING -  Doc file 'a.md'" in err and "Aborted with 2 warnings" in err
    assert "Building page" not in err
    assert f"The full log is {log}" in err
    assert log.read_text() == MKDOCS_OUTPUT


def test_deciding_lines_falls_back_to_the_last_lines_when_nothing_matches():
    assert build_docs.deciding_lines("one\ntwo\nthree\n") == "one\ntwo\nthree"


def test_the_served_directory_keeps_its_inode(tmp_path, monkeypatch):
    """site_dir is a hostPath mount, and a bind mount follows the INODE, not the path.

    Replacing the directory leaves the pod mounted on the old inode, which the cleanup
    then deletes -- nginx serves an empty tree and answers 403 until someone restarts
    the pod.
    """
    final = tmp_path / "site"
    final.mkdir()
    (final / "stale.html").write_text("old")
    inode_before = final.stat().st_ino

    def fake_run(argv, **kwargs):
        # Stand in for mkdocs: populate the staging dir it was told to write to.
        if "mkdocs" in argv:
            staging = Path(argv[argv.index("--site-dir") + 1])
            staging.mkdir(parents=True, exist_ok=True)
            (staging / "index.html").write_text("new")
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(build_docs.subprocess, "run", fake_run)
    assert build_docs.build_site(str(final)) is True
    assert final.stat().st_ino == inode_before, (
        "served directory was replaced, not updated"
    )


def test_the_build_stamp_is_written_into_the_site_not_the_repo(tmp_path):
    """The cron-liveness signal must never be committed.

    Committing it would rewrite a tracked file on every run, which is exactly the
    commit-per-run problem write_if_body_changed exists to prevent.
    """
    site = tmp_path / "site"
    site.mkdir()
    build_docs._write_build_stamp(site)
    assert (site / "build-info.json").is_file()
    assert not (build_docs.REPO / "build-info.json").exists()


def test_the_stamp_says_when_the_generators_did_not_run(tmp_path):
    """build-info.json IS the freshness signal -- docs-refresh.sh runs no deadman because
    this file is the deadman. But its dirty-tree and open-PR paths rebuild the site with
    --skip-generators, and the stamp must not refresh then: it would read fresh while the
    pages behind it had not been regenerated at all.
    """
    site = tmp_path / "site"
    site.mkdir()
    build_docs._write_build_stamp(site, "skipped")
    info = json.loads((site / "build-info.json").read_text())
    assert info["generators"] == "skipped", (
        "a site rebuilt without regeneration claims the same freshness as a full run"
    )


def test_both_skipping_call_sites_are_reported_as_skipped(monkeypatch):
    """--skip-generators is the flag BOTH deferring paths in docs-refresh.sh pass, so the
    status has to come off the flag rather than off the failure list -- which is empty in
    exactly the case that needs reporting."""
    seen = {}

    def fake_build(site_dir, generators="ok"):
        seen["generators"] = generators
        return True

    monkeypatch.setattr(build_docs, "build_site", fake_build)
    build_docs.main(["--site-dir", "/tmp/x", "--skip-generators"])
    assert seen["generators"] == "skipped"


def test_a_long_mkdocs_log_keeps_its_last_line():
    log = (
        "\n".join(f"INFO line {n}" for n in range(500))
        + "\nERROR - Aborted with 1 warning"
    )
    tail = build_docs.stderr_tail(log, 400)
    assert tail.endswith("ERROR - Aborted with 1 warning")
    assert len(tail) <= 400 and tail.startswith("INFO line")


def test_a_short_log_is_kept_whole():
    assert build_docs.stderr_tail("  one\ntwo\n", 400) == "one\ntwo"
