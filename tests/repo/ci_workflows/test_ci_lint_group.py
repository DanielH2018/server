"""The lint tools sit in their own uv group, and a CI job that runs no lint hook skips it.

actionlint-py ships no wheel, so installing it downloads the actionlint binary from a GitHub
release. A release outage then failed every job that installed it, the six pytest
shards included, though no test runs it. No dependency group but `lint` lists a lint tool, and
each job in any workflow that runs no prek hook sets `UV_NO_GROUP: lint`, at job or workflow
level.

Run: uv run pytest tests/repo/ci_workflows/test_ci_lint_group.py
"""

import re
import tomllib

from _helpers import REPO
from _workflow_rows import CI, load

LINT_TOOLS = {"actionlint-py", "zizmor", "pyright", "mkdocs-material", "ruff"}
KNOWN_LINT_FREE = {
    ("ci.yml", "pytest"),
    ("ci.yml", "pr_gates"),
    ("ci.yml", "flux_roundtrip"),
    ("ci.yml", "sops_manifest_type_proof"),
    ("promote.yml", "render"),
    ("render-diff.yml", "render-diff"),
    ("image-leg.yml", "image-leg"),
    ("flux-deletion-drill.yml", "drill"),
    ("prune-artifacts.yml", "prune"),
}
RUNS_A_HOOK = re.compile(
    r"\bprek run\b|\buv run (?:--\S+ )*(?:ruff|pyright|zizmor|actionlint|mkdocs)\b"
)


def _name(requirement: str) -> str:
    return re.split(r"[<>=!~;\[ ]", requirement, maxsplit=1)[0]


def _uses_uv(job: dict) -> bool:
    for step in job.get("steps") or []:
        if str(step.get("uses", "")) == "$/.github/actions/setup":
            return (step.get("with") or {}).get("uv", "true") != "false"
    return False


def _runs_a_hook(job: dict) -> bool:
    for step in job.get("steps") or []:
        if RUNS_A_HOOK.search(str(step.get("run", ""))):
            return True
        if (step.get("with") or {}).get("prek-cache-key"):
            return True
    return False


def split(workflow: dict) -> tuple[set[str], set[str]]:
    """The uv jobs that run a lint hook, and those that run none."""
    jobs = {n: j for n, j in workflow["jobs"].items() if _uses_uv(j)}
    linting = {n for n, j in jobs.items() if _runs_a_hook(j)}
    return linting, set(jobs) - linting


def workflow_problems(workflow: dict) -> list[str]:
    linting, lint_free = split(workflow)
    top = workflow.get("env") or {}
    found = []
    for name in sorted(lint_free):
        env = {**top, **(workflow["jobs"][name].get("env") or {})}
        if env.get("UV_NO_GROUP") != "lint":
            found.append(
                f"{name}: runs no lint hook but does not set UV_NO_GROUP: lint"
            )
    for name in sorted(linting):
        job = workflow["jobs"][name]
        scopes = [workflow, job, *(job.get("steps") or [])]
        if any("UV_NO_GROUP" in (s.get("env") or {}) for s in scopes):
            found.append(f"{name}: runs a lint hook but sets UV_NO_GROUP")
    return found


def test_the_lint_tools_sit_only_in_the_lint_group():
    groups = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))[
        "dependency-groups"
    ]
    holders = {
        g for g, listed in groups.items() if LINT_TOOLS & set(map(_name, listed))
    }
    assert holders == {"lint"}


def test_every_lint_free_job_skips_the_lint_group():
    paths = sorted((REPO / ".github/workflows").glob("*.yml"))
    workflows = {path.name: load(path.relative_to(REPO)) for path in paths}
    lint_free = {(name, job) for name, wf in workflows.items() for job in split(wf)[1]}
    assert KNOWN_LINT_FREE <= lint_free, sorted(lint_free)
    problems = {name: workflow_problems(wf) for name, wf in workflows.items()}
    assert {name: found for name, found in problems.items() if found} == {}


def test_a_lint_free_job_installing_the_group_is_flagged():
    broken = load(CI)
    del broken["jobs"]["pytest"]["env"]["UV_NO_GROUP"]
    assert workflow_problems(broken) == [
        "pytest: runs no lint hook but does not set UV_NO_GROUP: lint"
    ]
