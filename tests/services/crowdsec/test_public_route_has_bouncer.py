"""`k8s_public_route` and the CrowdSec bouncer on the edge move together.

The bouncer is read from the RENDERED output, never from the template text.
"""

import pytest

from lib import yaml_fast

from _k8s_render import host_context, render_role_template, traefik_static_config


def has_bouncer() -> bool:
    """Whether the rendered Traefik both DECLARES the bouncer and ATTACHES it.

    A declared middleware nothing attaches protects nothing.
    """
    dynamic = render_role_template("traefik", "dynamic.yaml")
    declared = any(
        "crowdsecLapiKeyFile" in str(doc)
        for doc in yaml_fast.safe_load_all(dynamic)
        if doc is not None
    )
    config = traefik_static_config()
    attached = any(
        "crowdsec" in mw
        for entry in (config.get("entryPoints") or {}).values()
        for mw in ((entry.get("http") or {}).get("middlewares") or [])
    )
    return declared and attached


def public_edge_problem(public: bool, bouncer: bool) -> str:
    """What is wrong with the pair, or an empty string when it is consistent."""
    if public and not bouncer:
        return (
            "k8s_public_route is on with no CrowdSec bouncer on the edge — an unprotected "
            "public edge one DNS record away."
        )
    if bouncer and not public:
        return (
            "the CrowdSec bouncer is on the edge with k8s_public_route off — not dangerous, "
            "but the two are meant to move together and one has drifted."
        )
    return ""


def test_the_public_route_and_the_bouncer_move_together() -> None:
    ctx = host_context()
    problem = public_edge_problem(bool(ctx["k8s_public_route"]), has_bouncer())
    assert not problem, problem


@pytest.mark.parametrize(
    ("public", "bouncer", "expect"),
    [
        (True, False, "unprotected public edge"),
        (False, True, "one has drifted"),
    ],
)
def test_the_verdict_rejects_a_mismatched_pair(
    public: bool, bouncer: bool, expect: str
) -> None:
    assert expect in public_edge_problem(public, bouncer)
