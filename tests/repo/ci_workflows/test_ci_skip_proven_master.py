"""A master push whose tree a green PR run already tested skips the repeated jobs.

WHY THIS IS A TEST. Three properties hold the design together, and each fails silently:

- A PR run is a full sweep. If a hook were scoped to changed files again, the
  push run that the proof skips would be the only place the scoped-out files were ever checked.
- Every job that repeats on a push waits for `prove` and skips only on `proven == 'true'`. A job
  that dropped the condition would run on the proven path and cost what the change saves, and a
  job that dropped `needs: prove` would read an unset output.
- The `prek` gate, the check-run that `ci_verdict` and `await_ci.py` read, passes
  on the proven path and fails on a skipped job anywhere else. GitHub counts a skipped required
  check as passing, so a gate that accepted `skipped` unconditionally would merge a red-by-skip.

The gate's pass condition is run, not read: its `run:` script is extracted from ci.yml and
executed against each combination of results.

Run: uv run pytest tests/repo/ci_workflows/test_ci_skip_proven_master.py
"""

import subprocess

import pytest
from _ci_conditions import DRAFT_ARM, ci_jobs, evaluate
from _workflow_rows import CI, load, triggers
from dev import tested_tree
from lib.proc_testing import fake_bin, path_with

GATE_NAME = "prek (lint + validate + tests + secrets)"
RECORD_STEP = "Record the tested tree on the PR head"
DEPENDENTS = (
    "hooks",
    "pr_gates",
    "pytest_plan",
    "pytest",
    "lockfile",
    "flux_roundtrip",
    "sops_manifest_type_proof",
    "host_packages_build",
    "host_packages",
    "host_packages_bootstrap",
    "host_tools_arm64",
)
# The env names the gate's script reads, one per dependency, in the order of DEPENDENTS.
GATE_ENV = (
    "HOOKS",
    "PR_GATES",
    "PYTEST_PLAN",
    "PYTEST",
    "LOCKFILE",
    "FLUX_ROUNDTRIP",
    "SOPS_TYPE_PROOF",
    "HOST_PACKAGES_BUILD",
    "HOST_PACKAGES",
    "HOST_PACKAGES_BOOTSTRAP",
    "HOST_TOOLS_ARM64",
)


def _normal(condition: object) -> str:
    return str(condition).strip().removeprefix("${{").removesuffix("}}").strip()


def test_pr_runs_do_not_scope_the_hooks():
    [sweep] = [
        s for s in ci_jobs()["hooks"]["steps"] if "prek run" in str(s.get("run", ""))
    ]
    assert "if" not in sweep
    assert "--all-files" in sweep["run"]


def _prove_argv(tmp_path, event: str) -> list[str]:
    """What the `prove` step hands `python3` on `event`, with git and python3 stubbed."""
    step = next(s for s in ci_jobs()["prove"]["steps"] if s.get("id") == "prove")
    assert step["env"]["PR_HEAD"] == "${{ github.event.pull_request.head.sha }}"
    seen = tmp_path / "argv"
    stubs = fake_bin(
        tmp_path / "bin",
        git="#!/usr/bin/env bash\necho the-tree\n",
        python3=f"#!/usr/bin/env bash\nprintf '%s\\n' \"$@\" > {seen}\n",
    )
    env = {
        "PATH": path_with(stubs),
        "GITHUB_EVENT_NAME": event,
        "GITHUB_REPOSITORY": "o/r",
        "GITHUB_SHA": "the-merge",
        "PR_HEAD": "the-head",
    }
    subprocess.run(["bash", "-c", step["run"]], env=env, timeout=30, check=True)
    return seen.read_text().split()


def test_a_push_asks_about_its_tree_and_a_pull_request_about_its_head(tmp_path):
    script = "scripts/dev/tested_tree.py"
    assert _prove_argv(tmp_path, "push") == [
        *[script, "prove", "--repo", "o/r"],
        *["--sha", "the-merge", "--tree", "the-tree"],
    ]
    assert _prove_argv(tmp_path, "pull_request") == [
        *[script, "prove-head", "--repo", "o/r", "--head", "the-head"],
    ]


def _dependent_runs(condition: str, prove: str, proven: str, cancelled: bool) -> bool:
    """Evaluate a dependent's `if:` as GitHub would, for one `prove` outcome on a push.

    The build passed and has work for every job that reads it, so only the proof decides.
    """
    python = (
        condition.replace(f" && {DRAFT_ARM}", "")
        .replace("needs.prove.result", repr(prove))
        .replace("needs.prove.outputs.proven", repr(proven))
        .replace("needs.host_packages_build.result", repr("success"))
        .replace("needs.host_packages_build.outputs.run-cases", repr("true"))
        .replace("needs.host_packages_build.outputs.k3s-download", repr("true"))
        .replace("needs.host_packages_build.outputs.arm64-tools", repr("true"))
        .replace("github.event_name", repr("push"))
        .replace("!cancelled()", str(not cancelled))
        .replace("&&", " and ")
        .replace("||", " or ")
    )
    # The input is ci.yml's own condition, with every name substituted by a literal.
    return eval(python)


@pytest.mark.parametrize(
    ("prove", "proven", "cancelled", "runs"),
    [
        # A timed-out `prove` runs the sweep even when it had set `proven=true`.
        ("cancelled", "true", False, True),
        ("cancelled", "true", True, True),
        ("cancelled", "", True, True),
        # A failed `prove` broke on the runner, so it falls back the same way.
        ("failure", "true", False, True),
        ("failure", "", True, True),
        # The proven path skips, and a cancel after `prove` concluded stops the sweep.
        ("success", "true", False, False),
        ("success", "false", False, True),
        ("success", "false", True, False),
        ("skipped", "", False, True),
    ],
)
def test_a_dependent_runs_when_prove_timed_out_and_skips_on_the_proof(
    prove, proven, cancelled, runs
):
    for job in DEPENDENTS:
        condition = _normal(ci_jobs()[job]["if"])
        assert _dependent_runs(condition, prove, proven, cancelled) is runs, job


def test_ci_skips_draft_prs_and_runs_when_one_is_marked_ready():
    """A draft PR runs no job, and `ready_for_review` starts its first real run.

    A fan-out batch opens its PR as a draft and pushes while it is reviewed. A job without the
    draft arm would run on every such push. Without `ready_for_review` in `types`, marking the
    PR ready would start nothing, and the PR would reach the landing with no CI at all.
    """
    assert triggers(load(CI))["pull_request"]["types"] == [
        "opened",
        "synchronize",
        "reopened",
        "ready_for_review",
    ]
    jobs = ci_jobs()
    assert {"prek", "renovate-config", *DEPENDENTS} <= set(jobs)
    unguarded = [
        name for name, job in jobs.items() if DRAFT_ARM not in _normal(job.get("if"))
    ]
    assert unguarded == []


def test_the_statuses_write_permission_is_on_the_gate_alone():
    jobs = ci_jobs()
    writers = [
        n for n, j in jobs.items() if "write" in (j.get("permissions") or {}).values()
    ]
    assert writers == ["prek"]
    assert jobs["prek"]["permissions"] == {"contents": "read", "statuses": "write"}
    assert load(CI)["permissions"] == {"contents": "read"}


def _record_step() -> dict:
    steps = ci_jobs()["prek"]["steps"]
    return next(s for s in steps if s.get("name") == RECORD_STEP)


def test_the_gate_records_the_merge_commits_tree_on_the_pr_head(tmp_path):
    record = _record_step()
    assert record["continue-on-error"] is True
    assert record["env"]["HEAD_SHA"] == "${{ github.event.pull_request.head.sha }}"
    calls = tmp_path / "calls"
    gh = f'#!/usr/bin/env bash\necho "$*" >> {calls}\necho "tree-of-${{2##*/}}"\n'
    env = {
        "PATH": path_with(fake_bin(tmp_path / "bin", gh=gh)),
        "GITHUB_REPOSITORY": "o/r",
        "GITHUB_SHA": "the-merge",
        "HEAD_SHA": "the-head",
        "RUN_URL": "the-run",
    }
    subprocess.run(["bash", "-c", record["run"]], env=env, timeout=30, check=True)
    read, posted = calls.read_text().splitlines()
    assert read.startswith("api repos/o/r/git/commits/the-merge ")
    assert posted.startswith("api repos/o/r/statuses/the-head ")
    assert f"context={tested_tree.CONTEXT} " in posted
    assert "description=tree-of-the-merge " in posted


@pytest.mark.parametrize(
    ("event", "facts", "records"),
    [
        ("pull_request", {}, True),
        ("pull_request", {"prove": "success", "proven": "false"}, True),
        # A proven run ran no job on the tree it would record.
        ("pull_request", {"prove": "success", "proven": "true"}, False),
        # A `prove` that said `true` and was then cancelled ran the sweep.
        ("pull_request", {"prove": "cancelled", "proven": "true"}, True),
        ("pull_request", {"same_repo": False}, False),
        ("push", {"prove": "success", "proven": "false"}, False),
        # A run that left test modules out records that every other job ran.
        ("pull_request", {"scope": "selected"}, True),
        (
            "pull_request",
            {"scope": "selected", "prove": "success", "proven": "true"},
            False,
        ),
        # No leg reached its select step, so nothing says the census ran.
        ("pull_request", {"scope": ""}, False),
    ],
    ids=[
        "unlabelled",
        "unproven",
        "proven",
        "cancelled",
        "fork",
        "push",
        "selected",
        "selected-proven",
        "no-scope",
    ],
)
def test_a_run_records_the_tree_it_tested_unless_it_was_proven(event, facts, records):
    condition = _record_step()["if"]
    assert evaluate(condition, event, **facts) is records


def _gate_exit(prove: str, proven: str, results: dict[str, str]) -> int:
    """Run the gate's own script with these results; its exit status is the check-run's."""
    gate = ci_jobs()["prek"]
    check = next(s for s in gate["steps"] if "env" in s and "HOOKS" in s["env"])
    env = {"PROVE": prove, "PROVEN": proven, "PATH": "/usr/bin:/bin"}
    env.update(
        {name: results[job] for name, job in zip(GATE_ENV, DEPENDENTS, strict=True)}
    )
    return subprocess.run(["bash", "-c", check["run"]], env=env, timeout=30).returncode


def _all(result: str, **override: str) -> dict[str, str]:
    return {job: override.get(job, result) for job in DEPENDENTS}


def test_the_gate_keeps_its_required_name_and_always_runs():
    gate = ci_jobs()["prek"]
    assert gate["name"] == GATE_NAME
    assert _normal(gate["if"]) == f"always() && {DRAFT_ARM}"
    assert "prove" in gate["needs"]


@pytest.mark.parametrize(
    ("prove", "proven", "results", "passes"),
    [
        # An ordinary PR run, and a push the proof declined: everything must have succeeded.
        ("skipped", "", _all("success"), True),
        ("success", "false", _all("success"), True),
        ("success", "", _all("success"), True),
        ("skipped", "", _all("success", hooks="failure"), False),
        # The build's own result reds the gate, so the jobs that skip after it cannot hide it.
        ("skipped", "", _all("success", host_packages_build="failure"), False),
        # The proven path: every dependent skipped, and the gate is green.
        ("success", "true", _all("skipped"), True),
        ("success", "true", _all("skipped", pytest="failure"), False),
        # A skip without a proof is a failure.
        ("success", "false", _all("skipped"), False),
        ("skipped", "", _all("skipped"), False),
        ("success", "", _all("success", host_packages="skipped"), False),
        # `proven` alone is not a proof when the job that wrote it did not succeed.
        ("failure", "true", _all("skipped"), False),
        ("cancelled", "", _all("cancelled"), False),
        # A timed-out `prove` proved nothing, so the full sweep decides.
        ("cancelled", "", _all("success"), True),
        ("cancelled", "true", _all("success"), True),
        ("cancelled", "true", _all("skipped"), False),
        ("cancelled", "", _all("success", pytest="failure"), False),
        ("failure", "", _all("success"), True),
        ("failure", "true", _all("success"), True),
        ("failure", "", _all("success", pytest="failure"), False),
    ],
)
def test_the_gate_passes_on_the_proven_path_and_nowhere_a_skip_is_unproven(
    prove, proven, results, passes
):
    assert (_gate_exit(prove, proven, results) == 0) is passes
