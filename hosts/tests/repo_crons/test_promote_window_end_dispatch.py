"""The end-of-window script dispatches promote for master's newest green commit, and nothing else.

These tests run the rendered `promote-window-end` script with `gh` stubbed: `gh api` prints the
commit a file holds, or fails, and `gh workflow run` records its arguments.

Run: uv run pytest hosts/tests/repo_crons/test_promote_window_end_dispatch.py
"""

from pathlib import Path

from _shell_render import render_shell_script
from lib.proc_testing import run, write_exec

SYS_USER = "windowuser"
GREEN = "0123456789abcdef0123456789abcdef01234567"


def _run(tmp_path: Path, api_out: str, api_rc: int = 0, dispatch_rc: int = 0):
    """Run the script once; return its result and the `gh workflow run` arguments it recorded."""
    home = tmp_path / "home"
    (home / "server").mkdir(parents=True)
    bin_dir = tmp_path / "bin"
    record = tmp_path / "dispatched"
    write_exec(
        bin_dir / "gh",
        f"""case "$1" in
  api) [ {api_rc} -eq 0 ] || exit {api_rc}; printf '%s\\n' '{api_out}' ;;
  workflow) printf '%s\\n' "$*" >> {record}; exit {dispatch_rc} ;;
esac
""",
    )
    body = render_shell_script(
        "components",
        "promote-window-end",
        "promote-window-end.sh.j2",
        overrides={"sys_user": SYS_USER},
    )
    script = tmp_path / "promote-window-end"
    script.write_text(body.replace(f"/home/{SYS_USER}", str(home)))
    result = run(["bash", str(script)], stub_bin=bin_dir)
    dispatched = record.read_text().splitlines() if record.exists() else []
    return result, dispatched


def test_it_dispatches_promote_on_master_for_the_newest_green_commit(tmp_path):
    result, dispatched = _run(tmp_path, GREEN)
    assert result.returncode == 0
    assert dispatched == [f"workflow run promote.yml --ref master -f sha={GREEN}"]
    assert f"status=up dispatched promote for {GREEN}" in result.stdout


def test_a_run_list_that_names_no_commit_dispatches_nothing_and_fails(tmp_path):
    for api_out, api_rc in (("null", 0), ("", 1)):
        result, dispatched = _run(tmp_path / str(api_rc), api_out, api_rc=api_rc)
        assert result.returncode == 1
        assert dispatched == []
        assert result.stdout.startswith("status=down")


def test_a_refused_dispatch_fails_the_unit(tmp_path):
    result, dispatched = _run(tmp_path, GREEN, dispatch_rc=1)
    assert result.returncode == 1
    assert len(dispatched) == 1
    assert f"status=down dispatching promote for {GREEN} failed" in result.stdout
