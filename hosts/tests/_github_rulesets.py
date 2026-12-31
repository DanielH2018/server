"""The refs the agent branch fence leaves open, read from the github-checks defaults."""

from _helpers import REPO
from lib import yaml_fast
from lib.json_types import as_object

DEFAULTS = REPO / "hosts/components/github-checks/defaults/main.yml"
FENCE = 24517167


def fence_exclusions() -> list[str]:
    declared: dict = as_object(yaml_fast.safe_load(DEFAULTS.read_text()), DEFAULTS.name)
    (fence,) = [rs for rs in declared["github_rulesets"] if rs["id"] == FENCE]
    refs = [ref.removeprefix("!") for ref in fence["covers"] if ref.startswith("!")]
    assert refs, "the fence declares no exclusions"
    return refs
