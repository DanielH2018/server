"""Guards for the Homelab eval sweep timer (the eval-sweep component of homelab-daniel-box).

Weekly hermetic run of every evals/cases/ case, rolled into evals/history.json by
evals/trend.py. Modeled on docs-refresh: the same PR-based publish (that
half is covered generically for every unattended committing job by
test_cron_scripts_publish_via_pr.py, which includes eval-run.sh.j2 in its SCRIPTS list).

What's specific to this unit, and what this file guards:

- It runs weekly, not daily -- a full hermetic sweep costs real API dollars
  (evals/README.md "Auth & fidelity"), so a tighter schedule would be a standing cost, not a
  safety margin.
- The service's PATH, HOME and credentials are held by hosts/lib/tests/components/test_eval_sweep_component.py.
- The script self-gates on an empty anthropic_api_key -- a host without that SOPS secret must
  install disarmed rather than red or silently non-hermetic.
- The key reaches the script through a systemd credential, never through its own body,
  and a run with no credential is the disarmed no-op that reports UP.
"""

import re

import pytest
from _shell_render import render_shell_script, rendered_shell_text
from lib import yaml_fast
from lib.json_types import as_object
from lib.proc_testing import run
from lib.repo_paths import REPO

_CHECK_LIB_PATH = "/usr/lib/homelab/homelab-check-lib.sh"
_CHECK_LIB = (
    REPO / "hosts" / "components" / "check-lib" / "files" / "homelab-check-lib.sh"
)

COMPONENT = REPO / "hosts/components/eval-sweep"
TIMER = (COMPONENT / "units/homelab-eval-sweep.timer").read_text()
SPEC: dict = as_object(
    yaml_fast.safe_load((COMPONENT / "component.yml").read_text()),
    "eval-sweep component.yml",
)
SCRIPT = rendered_shell_text("components", "eval-sweep", "eval-run.sh.j2")

KEY_VAR = "anthropic_api_key"
# A value no secret holds, so a render that carries it carries THIS variable's value.
KEY_SENTINEL = "eval-run-render-sentinel"


def test_the_timer_runs_weekly_on_sunday_at_two():
    calendar = re.search(r"^OnCalendar=(.*)$", TIMER, re.M)
    assert calendar, "the eval sweep timer has no OnCalendar="
    assert calendar.group(1).strip() == "Sun *-*-* 02:00:00", (
        "the eval sweep must run weekly, not daily -- a full hermetic sweep costs real API "
        "dollars per evals/README.md"
    )
    assert "homelab-eval-sweep.timer" in SPEC["enable"]


def _is_gated_on_the_api_key(text: str) -> bool:
    """Whether a script skips its run when ANTHROPIC_API_KEY is empty."""
    return bool(re.search(r'if\s+\[\s+-z\s+"\$ANTHROPIC_API_KEY"\s+\];\s+then', text))


def test_the_script_does_not_hold_the_api_key():
    # Rendered at a SENTINEL: an unset secret renders as the same empty string a wrong variable name
    # would. A key inside the script is printed by every grep, cat or diff over it.
    script = render_shell_script(
        "components",
        "eval-sweep",
        "eval-run.sh.j2",
        overrides={KEY_VAR: KEY_SENTINEL},
    )
    assert KEY_SENTINEL not in script, (
        "eval-run.sh renders a secret into its own body; read it from $CREDENTIALS_DIRECTORY"
    )
    assert f"$CRED_DIR/{KEY_VAR}" in script


def _run_script(tmp_path, key_text: str | None):
    """Run the rendered script whole; its status line lands on stderr.

    `sys_user` points at a home that does not exist, so a run that gets past the key gate stops
    at `cd "$REPO"` before any git, gh or paid API call.

    The caller's environment carries another key, so the credential file is the ONLY place a key
    can come from. A script that kept an inherited key gets past the gate with no credential.

    `TEXTFILE_DIR` points the exit hook's textfile at `tmp_path`, so the assertion reads this
    test's own file. leakguard would otherwise carry its temp directory into the hand-built
    environment; before it did, the write landed in node_exporter's real one.
    """
    creds = tmp_path / "creds"
    creds.mkdir()
    (tmp_path / "textfile").mkdir()
    if key_text is not None:
        (creds / KEY_VAR).write_text(key_text)
    script = tmp_path / "eval-run.sh"
    body = render_shell_script(
        "components",
        "eval-sweep",
        "eval-run.sh.j2",
        overrides={"sys_user": "eval-run-test-no-such-user"},
    )
    # The script sources the check library from the host's install path, which CI lacks, so point it
    # at the role's copy.
    assert _CHECK_LIB_PATH in body
    script.write_text(body.replace(_CHECK_LIB_PATH, str(_CHECK_LIB)))
    return run(
        ["bash", str(script)],
        cwd=tmp_path,
        env={
            "PATH": "/usr/bin:/bin",
            "HOME": str(tmp_path),
            "CREDENTIALS_DIRECTORY": str(creds),
            "ANTHROPIC_API_KEY": "inherited-from-the-caller",
            "TEXTFILE_DIR": str(tmp_path / "textfile"),
        },
    )


def test_a_run_with_no_credential_is_a_no_op_reporting_up(tmp_path):
    result = _run_script(tmp_path, key_text=None)
    assert result.returncode == 0, result.stderr
    assert (
        "status=up eval-run: skipped, no anthropic_api_key secret configured"
        in result.stderr
    ), result.stderr
    prom = (tmp_path / "textfile" / "eval-run.prom").read_text()
    assert 'homelab_check_success{check="eval-run"} 1' in prom, prom


def test_a_run_with_an_empty_credential_is_a_no_op_reporting_up(tmp_path):
    result = _run_script(tmp_path, key_text="")
    assert result.returncode == 0, result.stderr
    assert "status=up eval-run: skipped, no anthropic_api_key" in result.stderr


def test_a_run_with_a_key_credential_gets_past_the_gate(tmp_path):
    """The red half: without it the no-op tests above pass on a script that never arms."""
    result = _run_script(tmp_path, key_text=KEY_SENTINEL)
    assert "skipped, no anthropic_api_key" not in result.stderr, result.stderr
    assert "status=down eval-run: /home/eval-run-test-no-such-user/server missing" in (
        result.stderr
    ), result.stderr


def test_the_script_is_gated_on_the_api_key():
    assert _is_gated_on_the_api_key(SCRIPT), (
        "the script must skip the sweep when no anthropic_api_key secret exists, or it burns "
        "a Claude Code subscription session non-hermetically every week (evals/README.md "
        "Auth & fidelity)"
    )


def test_the_api_key_gate_scan_rejects_an_ungated_script():
    """The rejecting half: without it `_is_gated_on_the_api_key` could return True on anything."""
    assert not _is_gated_on_the_api_key('echo "no gate here"')


def _unchanged_arm_is_safe(script: str) -> bool:
    """Whether the git-diff-empty branch after trend.py fails closed rather than reporting up.

    Unlike docs-refresh's generator, a successful hermetic run always appends one entry per
    graded case to evals/history.json (evals/trend.py's record_run/write_json), so an
    unchanged file here is never a benign "nothing to do" -- it means trend.py crashed before
    writing (a malformed combined.json, an argparse error). There is no benign arm to protect,
    unlike GENERATORS_OK's branch in docs-refresh.sh.
    """
    marker = "TREND_RC=$?"
    if marker not in script:
        return False
    start = script.index(marker)
    if "if git diff --cached --quiet; then" not in script[start:]:
        return False
    arm_start = script.index("if git diff --cached --quiet; then", start)
    arm = script[arm_start : script.index("\nfi\n", arm_start)]
    return "PUSH_STATUS=up" not in arm and "exit 1" in arm


def test_a_trend_crash_is_not_laundered_as_up():
    assert _unchanged_arm_is_safe(SCRIPT), (
        "the history-unchanged arm after trend.py must fail closed (say_failure + exit 1), "
        "not report up — a crash there would read as a clean beat, the same GENERATORS_OK "
        "failure mode docs-refresh.sh already paid for once"
    )


def test_the_unchanged_arm_scan_rejects_a_laundered_version():
    """The rejecting half: without it `_unchanged_arm_is_safe` could return True unconditionally."""
    laundered = (
        "TREND_RC=$?\n"
        "if git diff --cached --quiet; then\n"
        "  PUSH_STATUS=up\n"
        "  exit 0\n"
        "fi\n"
    )
    assert not _unchanged_arm_is_safe(laundered)


def _no_signal_arm_reports_down(script: str) -> bool:
    """Whether trend.py's no-signal exit (2) fails closed before anything is staged."""
    marker = 'if [ "$TREND_RC" -eq 2 ]; then'
    if marker not in script or "git add evals/history.json" not in script:
        return False
    start = script.index(marker)
    arm = script[start : script.index("\nfi\n", start)]
    staged_after = script.index("git add evals/history.json") > start
    return staged_after and "PUSH_STATUS=up" not in arm and "exit 1" in arm


def test_a_sweep_with_no_healthy_trial_reports_down():
    assert _no_signal_arm_reports_down(SCRIPT), (
        "a sweep where every trial failed before grading measured nothing; it must report "
        "down and publish no history row (#8535)"
    )


_ARM = 'if [ "$TREND_RC" -eq 2 ]; then\n  say_failure "no healthy trial" "$TREND_OUT"\n{body}\nfi\n'
_STAGE = "git add evals/history.json\n"


@pytest.mark.parametrize(
    "script",
    [
        pytest.param("TREND_RC=$?\n" + _STAGE, id="no-arm"),
        pytest.param(
            _ARM.format(body="  PUSH_STATUS=up\n  exit 1") + _STAGE, id="reports-up"
        ),
        pytest.param(_ARM.format(body="  :") + _STAGE, id="falls-through"),
        pytest.param(_STAGE + _ARM.format(body="  exit 1"), id="arm-after-git-add"),
    ],
)
def test_the_no_signal_scan_rejects_a_script_that_publishes_it(script):
    """The rejecting half: each script here can still publish a no-signal sweep."""
    assert not _no_signal_arm_reports_down(script)


def test_the_no_signal_scan_accepts_a_minimal_closed_arm():
    """Non-vacuity for the rejects above: the same fixture shape with a correct arm passes."""
    assert _no_signal_arm_reports_down(_ARM.format(body="  exit 1") + _STAGE)


def _refused_engine_fails_the_run(script: str) -> bool:
    """Whether an engine exit 2 ends the run down before the reports merge.

    Exit 2 is an argument the engine refused, such as a skip list naming no known case, and that
    agent wrote no report. Folded in with exit 1, the merge would quietly measure fewer agents.
    """
    loop = re.search(r'--skip-file "\$SKIP_FILE".*?\ndone\n', script, re.S)
    merge = script.find("jq -s 'add'")
    if not loop or merge < 0:
        return False
    if not re.search(
        r'if \[ "\$ENGINE_RC" -eq 2 \]; then\n\s+REFUSED_AGENTS=', loop.group(0)
    ):
        return False
    arm_start = script.find('if [ -n "$REFUSED_AGENTS" ]; then', loop.end())
    if arm_start < 0 or arm_start > merge:
        return False
    arm = script[arm_start : script.index("\nfi\n", arm_start)]
    return "PUSH_STATUS=up" not in arm and "exit 1" in arm


def test_a_refused_engine_call_ends_the_run_down():
    assert _refused_engine_fails_the_run(SCRIPT), (
        "an engine exit 2 must end the run down before the merge, not count as a below-threshold "
        "agent"
    )


_LOOP = (
    'node run-evals.mjs --skip-file "$SKIP_FILE" --json x\nENGINE_RC=$?\n{branch}done\n'
)
_REFUSED = 'if [ "$ENGINE_RC" -eq 2 ]; then\n  REFUSED_AGENTS="$REFUSED_AGENTS a"\nfi\n'
_FAILED = 'if [ "$ENGINE_RC" -ne 0 ]; then\n  FAILED_AGENTS="$FAILED_AGENTS a"\nfi\n'
_REFUSED_ARM = 'if [ -n "$REFUSED_AGENTS" ]; then\n  say_failure x y\n{body}\nfi\n'
_MERGE = "jq -s 'add' x\n"


@pytest.mark.parametrize(
    "script",
    [
        pytest.param(
            _LOOP.format(branch=_FAILED) + _MERGE, id="exit-2-counts-as-a-failing-case"
        ),
        pytest.param(
            _LOOP.format(branch=_REFUSED) + _MERGE, id="no-arm-after-the-loop"
        ),
        pytest.param(
            _LOOP.format(branch=_REFUSED)
            + _MERGE
            + _REFUSED_ARM.format(body="  exit 1"),
            id="arm-after-the-merge",
        ),
        pytest.param(
            _LOOP.format(branch=_REFUSED)
            + _REFUSED_ARM.format(body="  PUSH_STATUS=up\n  exit 1")
            + _MERGE,
            id="reports-up",
        ),
    ],
)
def test_the_refused_engine_scan_rejects_a_run_that_merges_past_it(script):
    """The rejecting half: each script here records a sweep missing a refused agent's report."""
    assert not _refused_engine_fails_the_run(script)


def test_the_refused_engine_scan_accepts_a_minimal_closed_arm():
    """Non-vacuity for the rejects above: the same fixture shape with a correct arm passes."""
    script = (
        _LOOP.format(branch=_REFUSED) + _REFUSED_ARM.format(body="  exit 1") + _MERGE
    )
    assert _refused_engine_fails_the_run(script)
