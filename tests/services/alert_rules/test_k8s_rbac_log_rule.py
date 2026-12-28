"""KubernetesRbacChangedOutsideFlux counts an RBAC write unless Flux or k3s's start-up made it.

LogQL has no `promtool test rules`, so the rule's own line filters run here over audit-line
shapes. The fields are in the order the API server writes them, and the three k3s objects are the
ones it patches at start.

Run: uv run pytest tests/services/alert_rules/test_k8s_rbac_log_rule.py
"""

import json
import re

import pytest

from _helpers import K8S_ROLES
from lib import yaml_fast
from lib.json_types import as_object

LOG_RULES = K8S_ROLES / "loki-homelab" / "files" / "rules" / "homelab-logs.yaml"
RULE = "KubernetesRbacChangedOutsideFlux"
LINE_FILTER = re.compile(r"(\|=|!=|\|~|!~) `([^`]+)`")

ADMIN = "system:admin"
FLUX = "system:serviceaccount:flux-system:kustomize-controller"
SUPERVISOR = "system:k3s-supervisor"
CCM = "k3s-cloud-controller-manager"


def _line(
    user: str,
    name: str = "soak",
    resource: str = "clusterrolebindings",
    *,
    borrowed: str | None = None,
) -> str:
    """One successful RBAC patch as the audit log writes it."""
    event = {
        "kind": "Event",
        "verb": "patch",
        "user": {"username": user, "groups": ["system:authenticated"]},
        **({"impersonatedUser": {"username": borrowed}} if borrowed else {}),
        "userAgent": "deploy@node",
        "objectRef": {
            "resource": resource,
            "name": name,
            "apiGroup": "rbac.authorization.k8s.io",
        },
        "responseStatus": {"metadata": {}, "code": 200},
    }
    return json.dumps(event, separators=(",", ":"))


def _counted(line: str) -> bool:
    doc: dict = as_object(yaml_fast.safe_load(LOG_RULES.read_text()), "rules")
    [group] = doc["groups"]
    [rule] = [r for r in group["rules"] if r["alert"] == RULE]
    filters = LINE_FILTER.findall(rule["expr"])
    assert filters, f"{RULE}: expr holds no line filter"
    return all(
        bool(re.search(value, line) if "~" in op else value in line)
        != op.startswith("!")
        for op, value in filters
    )


@pytest.mark.parametrize(
    "line",
    [
        _line(ADMIN),
        _line(ADMIN, borrowed=FLUX),
        _line(ADMIN, CCM, borrowed=SUPERVISOR),
        _line(ADMIN, CCM),
        _line(SUPERVISOR),
        _line(SUPERVISOR, f"{CCM}-extra"),
        _line(SUPERVISOR, f"my-{CCM}"),
    ],
    ids=[
        "a-person",
        "a-person-as-flux",
        "a-person-as-k3s",
        "a-person-on-a-k3s-object",
        "k3s-another-object",
        "k3s-a-longer-name",
        "k3s-a-prefixed-name",
    ],
)
def test_a_write_the_rule_reports(line):
    assert _counted(line)


@pytest.mark.parametrize(
    "line",
    [
        _line(FLUX),
        _line("system:apiserver"),
        _line(SUPERVISOR, CCM),
        _line(SUPERVISOR, f"{CCM}-auth-delegator"),
        _line(SUPERVISOR, f"{CCM}-authentication-reader", "rolebindings"),
    ],
    ids=["flux", "apiserver", "k3s-ccm", "k3s-delegator", "k3s-reader"],
)
def test_a_write_the_rule_leaves_out(line):
    assert not _counted(line)
