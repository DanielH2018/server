"""`_netpol_peers.may_admit_on` counts every peer shape that can admit a pod.

Run: uv run pytest tests/k8s/edge/test_netpol_peers.py
"""

import pytest

from _netpol_peers import may_admit_on


@pytest.mark.parametrize(
    "peer",
    [
        {"podSelector": {"matchLabels": {"app": "x-verify"}}},
        {"podSelector": {}},
        {"ipBlock": {"cidr": "10.42.0.0/16"}},
        {
            "podSelector": {
                "matchExpressions": [
                    {"key": "app", "operator": "In", "values": ["x-verify"]}
                ]
            }
        },
        {"namespaceSelector": {}},
    ],
    ids=[
        "match-labels",
        "empty-selector",
        "ip-block",
        "match-expressions",
        "namespace",
    ],
)
def test_a_policy_that_admits_the_pod_is_flagged(peer):
    """Each peer shape that can admit `x-verify` shows up as its port; another app's does not."""
    policy = {
        "spec": {
            "ingress": [
                {"from": [peer], "ports": [{"port": 5678}]},
                {
                    "from": [{"podSelector": {"matchLabels": {"app": "x-runners"}}}],
                    "ports": [{"port": 5679}],
                },
            ]
        }
    }
    assert may_admit_on(policy, "x-verify") == [5678]
