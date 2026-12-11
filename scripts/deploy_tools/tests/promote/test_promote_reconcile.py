"""The `verdict-status` and `reconcile` jobs' shell, run as written under fakes.

A run that ended without its `settle` leaves `prod` apart from `last-good`.
`verdict-status` posts `verify`'s verdict on T as the commit status `homelab/promote-verdict`,
and a later run's `reconcile` reads it: a good status for `prod`'s digest moves `last-good`,
anything else writes `settle`'s hold. Both jobs check out nothing, so each test runs a
step's own `run:` under bash, with the `flux` fake and GHCR `curl` fake of
`test_promote_settle.py` and a `gh` fake that runs each `--jq` filter over FAKE_STATUSES.

Run: uv run pytest scripts/deploy_tools/tests/promote/test_promote_reconcile.py
"""

import json
import shutil

import pytest
from lib import yaml_fast
from lib.json_types import as_object
from lib.proc_testing import fake_bin
from lib.proc_testing import run as proc_run
from test_promote_settle import (
    DATE,
    FAKE_CURL,
    PROD_404,
    REPO_URL,
    REQUEST_ID,
    WORKFLOW,
    _fake,
    _functions,
    _step,
)

COMMIT = "c" * 40
DIGEST = "sha256:" + "1" * 64
LATER = "sha256:" + "f" * 64
CONTEXT = "homelab/promote-verdict"
MOVE = f"flux tag artifact {REPO_URL}@{DIGEST} --tag last-good"
HOLD = f"gh variable set DEPLOY_HOLD --body {COMMIT} unverified -R DanielH2018/server"

FAKE_GH = r"""#!/usr/bin/env bash
echo "gh $*" >> "$CALLS"
if [ -n "${FAKE_GH_FAIL:-}" ] && [[ "$*" == *"$FAKE_GH_FAIL"* ]]; then
  echo "fake gh: forced failure" >&2
  exit 1
fi
if [ "$1 $2" = "variable get" ]; then printf '%s\n' "${FAKE_HOLD-none}"; exit 0; fi
if [ "$1" = api ]; then
  filter=
  while [ $# -gt 0 ]; do
    [ "$1" = --jq ] && filter=$2
    shift
  done
  [ -z "$filter" ] || printf '%s' "${FAKE_STATUSES:-[]}" | jq -r "$filter"
fi
"""


@pytest.fixture(scope="module")
def jobs() -> dict:
    workflow: dict = as_object(
        yaml_fast.safe_load(WORKFLOW.read_text(encoding="utf-8")), WORKFLOW.name
    )
    return workflow["jobs"]


def _run(tmp_path, script: str, **env: str):
    """Run `script` under bash with the fakes, returning the result and the writes in order."""
    assert shutil.which("bash") and shutil.which("jq")
    calls = tmp_path / "calls"
    calls.write_text("")
    stub = fake_bin(
        tmp_path / "bin",
        flux=_fake("flux"),
        gh=FAKE_GH,
        docker=_fake("docker"),
        curl=FAKE_CURL,
        sleep="exit 0\n",
    )
    base = {
        "CALLS": str(calls),
        "GITHUB_OUTPUT": str(tmp_path / "github_output"),
        "GITHUB_REPOSITORY": "DanielH2018/server",
        "GH_ACTOR": "actor",
        "GITHUB_TOKEN": "job-token",
        "GH_TOKEN": "promote-token",
        "RUNNER_TEMP": str(tmp_path),
        "FAKE_REQUEST_ID": REQUEST_ID,
        "FAKE_DATE": DATE,
        "PATH": "/usr/bin:/bin",
        **_functions(),
    }
    result = proc_run(["bash", "-c", script], env={**base, **env}, stub_bin=stub)
    lines = calls.read_text().splitlines()
    return result, [
        line
        for line in lines
        if line.startswith(("flux tag", "gh variable set", "gh api"))
    ]


def _statuses(*entries: tuple[str, str]) -> str:
    """A statuses list, newest first, of `(state, description)` verdicts among flux's own."""
    body = [{"context": "flux/homelab", "state": "success", "description": "applied"}]
    body += [
        {"context": CONTEXT, "state": state, "description": description}
        for state, description in entries
    ]
    return json.dumps(body)


def _reconcile(tmp_path, jobs, **env: str):
    script = _step(jobs["reconcile"], "Apply the lost run's verdict")["run"]
    defaults = {
        "COMMIT": COMMIT,
        "DIGEST": DIGEST,
        "FAKE_PROD_DIGEST": DIGEST,
        "HOLD_FORM": "reset",
    }
    result, calls = _run(tmp_path, script, **{**defaults, **env})
    return result, [c for c in calls if not c.startswith("gh api")]


def _moved(tmp_path) -> bool:
    """Whether the step set `moved=true`, which gates the dispatch step after it."""
    output = tmp_path / "github_output"
    return output.exists() and "moved=true" in output.read_text().splitlines()


def test_the_dispatch_runs_only_after_the_apply_step_moved_last_good(jobs):
    apply = _step(jobs["reconcile"], "Apply the lost run's verdict")
    dispatch = _step(jobs["reconcile"], "Dispatch a run for a newer green commit")
    assert apply.get("id") == "apply"
    assert 'echo "moved=true" >> "$GITHUB_OUTPUT"' in apply["run"]
    assert dispatch.get("if") == "steps.apply.outputs.moved == 'true'"


# -- reconcile -------------------------------------------------------------------------------


def test_a_good_status_for_prods_digest_moves_last_good_is_clean(tmp_path, jobs):
    """The lost-settle tags: `prod` names the lost run's digest, which `last-good` does not."""
    result, calls = _reconcile(
        tmp_path, jobs, FAKE_STATUSES=_statuses(("success", f"good {DIGEST} reset"))
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == [MOVE]
    assert _moved(tmp_path), "the move must start the dispatch step"


def test_a_failed_move_sets_no_moved_output(tmp_path, jobs):
    result, _ = _reconcile(
        tmp_path,
        jobs,
        FAKE_STATUSES=_statuses(("success", f"good {DIGEST} reset")),
        FAKE_FLUX_FAIL="last-good",
    )
    assert result.returncode != 0
    assert not _moved(tmp_path)


@pytest.mark.parametrize(
    "statuses",
    [
        _statuses(("failure", f"failed {DIGEST} reset")),
        _statuses(("failure", f"none {DIGEST} reset")),
        _statuses(),
        _statuses(("success", f"good {LATER} reset")),
        _statuses(("failure", f"failed {LATER} stateful")),
        _statuses(
            ("failure", f"failed {DIGEST} reset"), ("success", f"good {DIGEST} reset")
        ),
    ],
    ids=[
        "failed",
        "no-verdict",
        "missing",
        "another-digest",
        "another-digests-form",
        "newest-is-failure",
    ],
)
def test_anything_but_a_good_status_for_prods_digest_writes_the_hold_is_flagged(
    tmp_path, jobs, statuses
):
    result, calls = _reconcile(tmp_path, jobs, FAKE_STATUSES=statuses)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == [HOLD], "last-good stays where it is"
    assert not _moved(tmp_path), "a hold dispatches nothing"


@pytest.mark.parametrize(
    ("form", "hold"),
    [("stateful", f"{COMMIT} stateful=unverified"), ("no-reset", COMMIT)],
    ids=["snapshot-role", "forward-only"],
)
def test_a_run_settle_would_not_reset_holds_in_settles_form_and_tags_held(
    tmp_path, jobs, form, hold
):
    result, calls = _reconcile(
        tmp_path, jobs, FAKE_STATUSES=_statuses(("failure", f"failed {DIGEST} {form}"))
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == [
        f"gh variable set DEPLOY_HOLD --body {hold} -R DanielH2018/server",
        f"flux tag artifact {REPO_URL}@{DIGEST} --tag held",
    ]


@pytest.mark.parametrize("form", ["", "stateful-ish"], ids=["empty", "unknown"])
def test_a_missing_status_with_a_hold_form_decide_never_writes_holds_nothing(
    tmp_path, jobs, form
):
    result, calls = _reconcile(tmp_path, jobs, HOLD_FORM=form)
    assert result.returncode != 0
    assert calls == []
    assert "is not stateful, no-reset or reset" in result.stdout


def test_a_standing_hold_is_left_in_place(tmp_path, jobs):
    result, calls = _reconcile(tmp_path, jobs, FAKE_HOLD=f"{'b' * 40} failed=bento-pdf")
    assert (result.returncode, calls) == (0, [])
    assert "already reads" in result.stdout


@pytest.mark.parametrize("verdict", ["good", "failed"])
def test_a_prod_a_later_run_moved_writes_nothing(tmp_path, jobs, verdict):
    state = "success" if verdict == "good" else "failure"
    result, calls = _reconcile(
        tmp_path,
        jobs,
        FAKE_PROD_DIGEST=LATER,
        FAKE_STATUSES=_statuses((state, f"{verdict} {DIGEST} reset")),
    )
    assert (result.returncode, calls) == (0, [])
    assert "a later run moved it" in result.stdout
    assert not _moved(tmp_path)


def test_an_unread_status_writes_nothing_and_fails(tmp_path, jobs):
    result, calls = _reconcile(tmp_path, jobs, FAKE_GH_FAIL="statuses")
    assert result.returncode != 0
    assert calls == []
    assert "could not be read" in result.stdout


def test_an_unread_prod_writes_nothing_and_fails(tmp_path, jobs):
    result, calls = _reconcile(tmp_path, jobs, FAKE_PROD_STATUS="503")
    assert result.returncode != 0
    assert calls == []


def test_an_absent_prod_writes_nothing_and_fails(tmp_path, jobs):
    result, calls = _reconcile(
        tmp_path, jobs, FAKE_PROD_STATUS="404", FAKE_PROD_DIGEST=""
    )
    assert result.returncode != 0
    assert calls == []
    assert "could not be read" in result.stdout
    assert PROD_404 in result.stderr


# -- verdict-status --------------------------------------------------------------------------


def _post(tmp_path, jobs, verdict: str, hold_form: str = "reset"):
    script = _step(jobs["verdict-status"], "Post the verdict status")["run"]
    env = {"TARGET": COMMIT, "DIGEST": DIGEST, "VERDICT": verdict, "RUN_URL": "u"}
    return _run(tmp_path, script, HOLD_FORM=hold_form, **env)


@pytest.mark.parametrize(
    ("verdict", "state", "described"),
    [
        ("good", "success", "good"),
        ("failed", "failure", "failed"),
        ("", "failure", "none"),
    ],
    ids=["good", "failed", "no-verdict"],
)
def test_each_verdict_posts_its_status_on_t_with_the_digest(
    tmp_path, jobs, verdict, state, described
):
    result, calls = _post(tmp_path, jobs, verdict)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == [
        f"gh api -X POST repos/DanielH2018/server/statuses/{COMMIT} -f state={state} "
        f"-f context={CONTEXT} -f description={described} {DIGEST} reset -f target_url=u"
    ]


@pytest.mark.parametrize("form", ["stateful", "no-reset"])
def test_the_status_names_decides_hold_form(tmp_path, jobs, form):
    result, calls = _post(tmp_path, jobs, "failed", form)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"-f description=failed {DIGEST} {form} " in calls[0]


@pytest.mark.parametrize("form", ["", "stateful-ish"], ids=["empty", "unknown"])
def test_a_hold_form_decide_never_writes_posts_nothing(tmp_path, jobs, form):
    result, calls = _post(tmp_path, jobs, "failed", form)
    assert result.returncode != 0
    assert calls == []
    assert "is not stateful, no-reset or reset" in result.stdout


def test_a_superseded_verdict_posts_nothing(tmp_path, jobs):
    result, calls = _post(tmp_path, jobs, "superseded")
    assert (result.returncode, calls) == (0, [])
