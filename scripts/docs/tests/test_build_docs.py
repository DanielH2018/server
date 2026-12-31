"""build_docs must degrade rather than abort.

One failing generator leaves one stale page. One failing generator that aborts the
run leaves every page stale, and the site build never happens at all.

Run: uv run pytest scripts/docs/tests/test_build_docs.py
"""

import importlib
import importlib.util
import json
import subprocess
import time

import pytest

from docs import build_docs


def test_a_failing_generator_does_not_stop_the_others(monkeypatch):
    calls: list[str] = []

    def fake_run_one(argv, out):
        calls.append(argv[0])
        return 1 if "service_catalog.py" in argv[0] else 0

    monkeypatch.setattr(build_docs, "run_one", fake_run_one)
    assert build_docs.run_generators() == ["scripts/docs/service_catalog.py"]
    assert "scripts/docs/reference/critical_memory.py" in calls


def test_a_generator_that_raises_is_one_failure_not_an_aborted_run():
    """The reject half of the in-process driver.

    A subprocess could only fail by exiting non-zero. An imported generator can raise, and
    an uncaught exception would abort every generator after it -- a failure mode process
    isolation made impossible.
    """

    def boom():
        raise RuntimeError("boom")

    assert build_docs.guarded("scripts/docs/x.py", boom) == 1


@pytest.mark.parametrize(
    ("exit_with", "code"),
    [
        pytest.param(2, 2, id="argparse-rejection-keeps-its-code"),
        pytest.param("no readable kubeconfig", 1, id="message-is-not-read-as-a-code"),
    ],
)
def test_a_generator_that_exits_is_one_failure_not_an_aborted_run(exit_with, code):
    """`SystemExit` is not an `Exception`, so it needs its own arm."""

    def bail():
        raise SystemExit(exit_with)

    assert build_docs.guarded("scripts/docs/x.py", bail) == code


def test_a_generator_that_overruns_its_timeout_is_one_failure():
    """The reject half of the SIGALRM guard.

    `reference/critical_memory.py` reaches the network. Without a deadline a hung read holds
    the git-tree lock the docs cron takes for its whole life.
    """
    assert (
        build_docs.guarded("scripts/docs/x.py", lambda: time.sleep(5), timeout=1) == 1
    )


def test_a_generator_that_succeeds_keeps_its_exit_code():
    """The accept half: the guard must not turn a clean run into a failure."""
    assert build_docs.guarded("scripts/docs/x.py", lambda: 0) == 0


def test_every_generator_resolves_to_an_importable_module():
    """The driver derives the module from the path; a moved generator must fail HERE.

    Without this the failure surfaces as a stale page twelve hours later, reported by
    nothing but the date on that page.
    """
    for argv, _out in build_docs.GENERATORS:
        module = build_docs._module_name(argv[0])
        assert importlib.util.find_spec(module) is not None, f"{argv[0]} -> {module}"
        assert module.count(".") >= 1


REFERENCE = "scripts/docs/reference"


@pytest.mark.parametrize(
    "source",
    [
        "scripts/docs/service_catalog.py",
        f"{REFERENCE}/crons.py",
        f"{REFERENCE}/decisions.py",
        f"{REFERENCE}/hosts.py",
        f"{REFERENCE}/networking.py",
        f"{REFERENCE}/scripts.py",
        f"{REFERENCE}/secrets.py",
        f"{REFERENCE}/size.py",
        f"{REFERENCE}/state.py",
    ],
)
def test_every_reference_page_opens_with_its_banner_and_ends_with_one_newline(source):
    """The hand-edit hook reads the banner, and end-of-file-fixer rejects a second newline."""
    module = importlib.import_module(build_docs._module_name(source))
    page = module.render_markdown([None] * 3 if source.endswith("size.py") else [])
    assert page.startswith(f"---\ngenerated_from: {source}\n")
    assert page.endswith("\n") and not page.endswith("\n\n")


def _main(monkeypatch, *flags, failed=(), built=True):
    """`main`'s exit code, the generator runs it made, and each `build_site` call's arguments."""
    ran: list[str] = []
    sites: list[tuple[str, str]] = []
    monkeypatch.setattr(
        build_docs, "run_generators", lambda: ran.append("x") or list(failed)
    )
    monkeypatch.setattr(
        build_docs, "build_site", lambda *args: sites.append(args) or built
    )
    return build_docs.main(["--site-dir", "/tmp/x", *flags]), ran, sites


def test_main_exits_nonzero_when_a_generator_failed(monkeypatch):
    """The site is still built: a stale page beats no page."""
    failed = ["scripts/docs/service_catalog.py"]
    code, _, sites = _main(monkeypatch, failed=failed)
    assert (code, sites) == (2, [("/tmp/x", "failed: service_catalog.py")])


def test_main_exits_nonzero_when_the_site_build_failed(monkeypatch):
    assert _main(monkeypatch, built=False)[0] == 3


def test_skip_generators_runs_none(monkeypatch):
    """docs-refresh.sh passes the flag while an earlier run's PR is open, or it would publish a
    duplicate. The stamp must say `skipped`, which the empty failure list cannot."""
    _, ran, sites = _main(monkeypatch, "--skip-generators")
    assert (ran, sites) == ([], [("/tmp/x", "skipped")])


def _fake_build(monkeypatch, built, failing=None):
    """Stand in for zensical, which fills the checkout's `site/`, and rsync, which copies nothing."""

    def fake_run(argv, **kwargs):
        if "zensical" in argv:
            built.mkdir(exist_ok=True)
            (built / "index.html").write_text("new")
            (built / "search.json").write_text('{"items": []}')
        return subprocess.CompletedProcess(argv, int(failing in argv), "", "error")

    monkeypatch.setattr(build_docs.subprocess, "run", fake_run)


@pytest.mark.parametrize("failing", ["zensical", "rsync"])
def test_a_failed_build_leaves_the_previous_site_in_place(
    tmp_path, monkeypatch, failing
):
    """The pod serves this directory, and zensical empties its output directory before it writes."""
    final = tmp_path / "site"
    final.mkdir()
    (final / "index.html").write_text("previous")
    built = tmp_path / "built"
    _fake_build(monkeypatch, built, failing)
    assert build_docs.build_site(str(final), built=built) is False
    assert (final / "index.html").read_text() == "previous"


# Two findings of a zensical 0.1.7 strict build, with the source excerpts and traceback cut short.
STRICT_STDERR = """\
\x1b[33mWarning:\x1b[0m page does not exist
     \x1b[38;5;246m╭─\x1b[0m\x1b[38;5;246m[\x1b[0m deploy/deploying.md:162:5 \x1b[38;5;246m]\x1b[0m
 \x1b[38;5;246m162 │\x1b[0m [a](nope.md)
WARNING -  Redirect target 'gone.md' does not exist!
2 issues found
Traceback (most recent call last):
    build(os.path.abspath(config_file), kwargs)
RuntimeError: Aborted because --strict flag is set
"""


def test_a_failed_build_reports_each_finding_and_its_place():
    """The docs cron's alert carries only these lines."""
    assert build_docs.deciding_lines(STRICT_STDERR).splitlines() == [
        "Warning: page does not exist",
        "     ╭─[ deploy/deploying.md:162:5 ]",
        "WARNING -  Redirect target 'gone.md' does not exist!",
        "RuntimeError: Aborted because --strict flag is set",
    ]


def test_the_served_directory_keeps_its_inode(tmp_path, monkeypatch):
    """site_dir is a hostPath mount, and a bind mount follows the inode, not the path.

    Replacing the directory leaves nginx on a deleted tree, answering 403 until someone
    restarts the pod.
    """
    final = tmp_path / "site"
    final.mkdir()
    inode_before = final.stat().st_ino
    built = tmp_path / "built"
    _fake_build(monkeypatch, built)
    assert build_docs.build_site(str(final), built=built) is True
    assert final.stat().st_ino == inode_before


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
