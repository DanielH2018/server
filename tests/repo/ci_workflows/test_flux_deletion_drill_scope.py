"""Which runs of the Flux deletion drill do its work: the scoped pull request, and the weekly run.

The scope step's `run:` is executed in a scratch repository, and each later step's `if:` is
evaluated for the event.

Run: uv run pytest tests/repo/ci_workflows/test_flux_deletion_drill_scope.py
"""

import re

import pytest
from _ci_conditions import evaluate
from _helpers import REPO
from _row_table import tracked
from _workflow_rows import index_of, jobs, load, steps
from lib.git_testing import commit, git, init_repo, scrubbed_env
from lib.proc_testing import run, write_exec

DRILL = jobs(load(".github/workflows/flux-deletion-drill.yml"))["drill"]
SCOPE_AT = index_of(DRILL, "scope")
SCOPE = steps(DRILL)[SCOPE_AT]

# What Flux decides a deletion by: `spec.prune`, `spec.deletionPolicy` and the prune label, as a
# quoted key or a keyword argument, and the typed fields `bundle.py` takes the first two from.
_DECIDES = re.compile(
    r'"prune"|"deletionPolicy"|kustomize\.toolkit\.fluxcd\.io/prune'
    r"|\b(?:prune|deletionPolicy|orphan|deleted_with_role)="
    r"|\bprune: bool = |\bdeleted_with_role: bool\b"
)
# The files that match for something other than an object a case of the drill applies through Flux.
NOT_DRILLED = {
    "scripts/renderer/renderer_lib/roundtrip.py": "the fixture of ci.yml's flux_roundtrip job",
    "scripts/renderer/renderer_lib/namespace.py": (
        "the homelab Namespace, whose label test_renderer_homelab_namespace.py holds"
    ),
    "k8s/roles/traefik/builder_lib/rbac.py": "an object of one role",
    "k8s/roles/longhorn-restore-drill/builder.py": "an object of one role",
    "k8s/roles/crowdsec/files/bouncer_prune.py": "the `cscli bouncers prune` subcommand",
}


def _scope_paths() -> list[str]:
    listed = re.search(r'\.\.\.HEAD" -- (.*?); then', SCOPE["run"], re.DOTALL)
    assert listed, 'the scope step no longer lists its paths after `...HEAD" --`'
    return listed[1].replace("\\\n", " ").split()


def _undrilled_writers(texts: dict[str, str], in_scope: set[str]) -> list[str]:
    """The files of `texts` that decide a deletion and that neither list names."""
    return sorted(
        path
        for path, text in texts.items()
        if _DECIDES.search(text) and path not in in_scope | NOT_DRILLED.keys()
    )


def test_each_scope_path_names_a_tracked_file():
    paths = _scope_paths()
    assert "scripts/renderer/renderer_lib/prune_label.py" in paths
    assert [path for path in paths if not tracked(path)] == []


def test_every_file_that_decides_a_deletion_is_in_scope_or_excused():
    sources = tracked("scripts/renderer/*.py", "scripts/lib/*.py", "k8s/roles/*.py")
    texts = {p: (REPO / p).read_text() for p in sources if "/tests/" not in p}
    in_scope = set(tracked(*_scope_paths()))
    assert _undrilled_writers(texts, in_scope) == []
    assert "scripts/renderer/renderer_lib/bundle.py" in _undrilled_writers(texts, set())
    assert {p for p in NOT_DRILLED if not _DECIDES.search(texts[p])} == set()


@pytest.mark.parametrize(
    "text",
    [
        'spec["deletionPolicy"] = "Orphan"',
        'spec["prune"] = False',
        'spec = {"prune": False}',
        "spec.update(prune=False)",
        "tag_kustomization(tag, False, timeout, orphan=False)",
        'labels["kustomize.toolkit.fluxcd.io/prune"] = "enabled"',
    ],
)
def test_a_new_writer_of_a_deciding_field_is_flagged(text):
    new = {"scripts/renderer/renderer_lib/new.py": text}
    assert _undrilled_writers(new, set()) == list(new)


@pytest.mark.parametrize(
    ("edits", "changed"),
    [
        ({"scripts/renderer/renderer_lib/prune_label.py": "new"}, "true"),
        ({"k8s/roles/flux/files/gotk-components.yaml": None}, "true"),
        ({"hosts/packages/homelab-tools/package.yml": "new"}, "true"),
        ({"scripts/renderer/tests/fixtures/deletion_drill/x/pvc.yaml": "new"}, "true"),
        ({"scripts/renderer/builders/servarr.py": "new"}, "false"),
        ({"k8s/roles/zot/defaults/main.yml": "new"}, "false"),
        ({"docs/recovery/break-glass.md": "new"}, "false"),
    ],
    ids=["writer", "deleted", "tool-pins", "fixture", "builder", "zot", "runbook"],
)
def test_only_a_diff_that_can_change_a_deletion_is_in_scope(tmp_path, edits, changed):
    repo = init_repo(tmp_path / "repo")
    commit(repo, "base", **dict.fromkeys(edits, "old"))
    git(repo, "update-ref", "refs/remotes/origin/master", "HEAD")
    commit(repo, "the pull request", **edits)
    workspace = tmp_path / "workspace"
    (workspace / "scripts/dev").mkdir(parents=True)
    write_exec(workspace / "scripts/dev/pr_changed_files.sh", "#!/usr/bin/env bash\n")
    output = tmp_path / "output"
    env = scrubbed_env(
        BASE_REF="master", GITHUB_WORKSPACE=str(workspace), GITHUB_OUTPUT=str(output)
    )
    run(["bash", "-c", SCOPE["run"]], cwd=repo, env=env, check=True)
    assert output.read_text() == f"changed={changed}\n"


def _works(event: str, changed: str) -> set[bool]:
    """Whether each step after the scope step runs, the failure dump judged on a failed job."""
    found = set()
    for step in steps(DRILL)[SCOPE_AT + 1 :]:
        condition = step["if"].replace("steps.scope.outputs.changed", repr(changed))
        found.add(evaluate(condition.replace("failure()", "True"), event))
    return found


def test_the_weekly_run_and_a_dispatch_do_the_work_with_no_scope_to_read():
    weekly = jobs(load(".github/workflows/flux-deletion-drill-weekly.yml"))["drill"]
    assert weekly["uses"] == "$/.github/workflows/flux-deletion-drill.yml"
    # A called job that asks for more than its caller grants fails before its first step.
    assert DRILL["permissions"].items() <= weekly["permissions"].items()
    # `github.event_name` in a called workflow is the caller's event.
    assert _works("schedule", "") == {True}
    assert _works("workflow_dispatch", "") == {True}


def test_a_pull_request_does_the_work_only_in_scope():
    assert _works("pull_request", "true") == {True}
    assert _works("pull_request", "false") == {False}
