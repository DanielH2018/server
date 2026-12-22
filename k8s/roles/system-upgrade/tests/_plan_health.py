"""What Flux reads from a Plan through the role's three health expressions, for its tests.

Used by test_plan_health_exprs.py and test_plan_health_exprs_properties.py.
"""

from _mini_cel import evaluate

from lib import yaml_fast
from lib.json_types import as_object
from lib.k8s_roles import role_defaults
from lib.repo_paths import SYSTEM_UPGRADE_DEFAULTS

PIN = str(
    as_object(
        yaml_fast.safe_load(SYSTEM_UPGRADE_DEFAULTS.read_text()),
        "system-upgrade defaults",
    )["k3s_version"]
)
COMPLETE_TRUE = {"type": "Complete", "status": "True", "reason": "Complete"}
JOB_FAILED = {"type": "Complete", "status": "False", "reason": "JobFailed"}
RESOLVED = {"type": "Complete", "status": "False", "reason": "Resolved"}


def exprs() -> dict[str, str]:
    """The role's one CustomHealthCheck, as the Kustomization carries it."""
    found, problems = role_defaults(["system-upgrade"])
    assert problems == []
    [check] = found["system-upgrade"].health_check_exprs
    assert (check["apiVersion"], check["kind"]) == ("upgrade.cattle.io/v1", "Plan")
    return check


def state(check: dict[str, str], obj: dict) -> str:
    """Flux's order: `inProgress`, then `failed`, then `current`; none true reads InProgress."""
    if evaluate(check["inProgress"], obj):
        return "InProgress"
    if evaluate(check["failed"], obj):
        return "Failed"
    if evaluate(check["current"], obj):
        return "Current"
    return "InProgress"
