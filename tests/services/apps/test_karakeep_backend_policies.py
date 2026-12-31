"""karakeep cannot leave Init without the two NetworkPolicies admitting it to its backends.

The Deployment's `wait-for-deps` initContainer retries `karakeep-chrome:9222` and
`karakeep-meilisearch:7700` in an UNBOUNDED loop, so with either policy absent or on another
port the pod sits in Init forever, with no restart count to read and no CrashLoopBackOff.

The policy ships in the role that renders its backend. `build_k8s_dep_map` derives a role's edges
from its own directory, so a policy in a sibling role would have no ordering against the pod
that waits for it.

Run: uv run pytest tests/services/apps/test_karakeep_backend_policies.py
"""

import pytest
from _k8s_render import pod_spec, rendered_docs

# Backend workload -> the port wait-for-deps dials.
BACKENDS = {"karakeep-chrome": 9222, "karakeep-meilisearch": 7700}
CONSUMER = "karakeep"


def _admits(policy: dict, consumer: str, port: int) -> bool:
    """Whether some ingress rule admits `consumer` by pod label on exactly `port`."""
    return any(
        consumer
        in {
            ((src.get("podSelector") or {}).get("matchLabels") or {}).get("app")
            for src in rule.get("from") or []
        }
        and {entry.get("port") for entry in rule.get("ports") or []} == {port}
        for rule in policy["spec"].get("ingress") or []
    )


@pytest.mark.parametrize(
    ("consumer", "port"),
    [
        pytest.param(CONSUMER, 7701, id="wrong-port"),
        pytest.param("karakeep-archive-pruner", 7700, id="another-caller"),
    ],
)
def test_a_policy_that_does_not_admit_the_caller_is_flagged(consumer: str, port: int):
    source = {"podSelector": {"matchLabels": {"app": CONSUMER}}}
    policy = {"spec": {"ingress": [{"from": [source], "ports": [{"port": 7700}]}]}}
    assert _admits(policy, CONSUMER, 7700)
    assert not _admits(policy, consumer, port)


@pytest.mark.parametrize(("backend", "port"), BACKENDS.items())
def test_each_backends_role_ships_the_policy_for_the_port_the_init_container_dials(
    backend: str, port: int
):
    [(role, deployment)] = [
        (role, doc)
        for role, _tpl, doc in rendered_docs()
        if doc["kind"] == "Deployment" and doc["metadata"]["name"] == backend
    ]
    [(policy_role, policy)] = [
        (role, doc)
        for role, _tpl, doc in rendered_docs()
        if doc["kind"] == "NetworkPolicy"
        and "Ingress" in doc["spec"]["policyTypes"]
        and doc["spec"]["podSelector"].get("matchLabels") == {"app": backend}
    ]
    exposed = {
        exposed["containerPort"]
        for container in pod_spec(deployment)["containers"]
        for exposed in container.get("ports") or []
    }
    assert port in exposed
    assert _admits(policy, CONSUMER, port)
    assert policy_role == role
