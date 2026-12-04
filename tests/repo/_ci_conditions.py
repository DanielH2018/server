"""ci.yml's jobs, and its `if:` conditions evaluated as GitHub would for one event."""

from _helpers import REPO
from lib import yaml_fast

CI_WORKFLOW = REPO / ".github" / "workflows" / "ci.yml"
# The draft arm skips every job on a draft PR; `test_ci_skips_draft_prs` says why.
DRAFT_ARM = "github.event.pull_request.draft != true"
LABELLED = "contains(github.event.pull_request.labels.*.name, 'landing-batch')"
SAME_REPO = "github.event.pull_request.head.repo.full_name == github.repository"
QUEUE_BRANCH = "startsWith(github.head_ref, 'queue/')"


def ci_jobs() -> dict:
    return yaml_fast.safe_load(CI_WORKFLOW.read_text())["jobs"]


def evaluate(condition: str, event: str, **facts: object) -> bool:
    """Evaluate one of ci.yml's conditions as GitHub would, for one event and its facts."""
    python = (
        " ".join(condition.split())
        .replace(LABELLED, str(facts.get("labelled", False)))
        .replace(DRAFT_ARM, str(not facts.get("draft", False)))
        .replace(SAME_REPO, str(facts.get("same_repo", True)))
        .replace(QUEUE_BRANCH, str(facts.get("queue", False)))
        .replace("needs.prove.result", repr(facts.get("prove", "skipped")))
        .replace("needs.prove.outputs.proven", repr(facts.get("proven", "")))
        .replace("needs.pytest.outputs.scope", repr(facts.get("scope", "full")))
        .replace("github.event_name", repr(event))
        .replace("!(", "not (")
        .replace("&&", " and ")
        .replace("||", " or ")
    )
    # The input is ci.yml's own condition, with every name substituted by a literal.
    return eval(python)
