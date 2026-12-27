"""Traefik and Authelia must render without CrowdSec for a cluster that does not run it.

The `crowdsec` role is not in the staging cluster's subset, so `crowdsec:8080` does not
resolve there. An ungated agent sidecar would fail every start against a LAPI that is not there,
and an ungated bouncer blocks requests once its LAPI pulls keep failing — a false failure, which
is the class docs/archive/staging-cluster.md Decision 5 exists to avoid.

Traefik and Authelia each have their own flag, because one shared variable would have to live in
k8s/vars.yml, a path every k8s role's render reads. A dangling `crowdsec` Middleware reference on
an entrypoint is the failure to catch: Traefik disables plugins silently when the bouncer is gone,
so every request through that entrypoint fails while the pod reads healthy.

`tests/k8s/flux/test_staging_opt_out_flags_render.py` holds that the flag defaults on.
"""

import pytest

from lib import yaml_fast
from lib.render_guard import load_yaml
from lib.repo_paths import K8S_ROLES

from _k8s_render import (
    host_context,
    render_role_template,
    render_texts,
    traefik_static_config,
)

_FLAGS = {
    "traefik": "traefik_k8s_manage_crowdsec",
    "authelia": "authelia_k8s_manage_crowdsec",
}
_DEPLOYMENT = "deployment.yaml"


def _flagged_files(role: str) -> list[str]:
    """Each file of `role`'s builder that renders with the flag off, its claims left out."""
    texts = render_texts({_FLAGS[role]: False}, only=frozenset({role}))
    return sorted(
        name
        for _role, name, _text in texts
        if not name.startswith(("claim-", "secret-"))
    )


def _render(role: str, template: str, **overrides) -> str:
    return render_role_template(role, template, overrides)


@pytest.mark.parametrize("role", sorted(_FLAGS))
def test_nothing_names_crowdsec_once_the_flag_is_off(role: str) -> None:
    """The completeness rule: no CrowdSec VARIABLE may still be read with the flag off.

    A text scan for the word cannot express this. Both roles carry prose that legitimately
    names CrowdSec — the traefik-logs mount, the access-log-rotate rationale, Authelia's
    log-path comment — and Authelia's sits inside a block scalar, so it survives parsing as
    string content rather than as a comment.

    Instead every CrowdSec variable is given a sentinel value. A reference that renders is a
    reference that survived, wherever it hides. The agent's Secret is excluded because the
    flag retires the whole file: each builder stops writing `crowdsec-secret.yaml`.
    """
    sentinel = "SURVIVING-CROWDSEC-REFERENCE"
    role_vars = load_yaml(K8S_ROLES / role / "defaults" / "main.yml")
    crowdsec_vars: dict[str, object] = {
        name: sentinel
        for name in [*role_vars, "crowdsec_k8s_lapi_port"]
        # The flag's own name matches and a sentinel STRING is truthy, so setting it here would
        # switch the subsystem back on and the check would pass vacuously.
        if ("crowdsec" in name or "bouncer" in name) and name != _FLAGS[role]
    }
    # The crowdsec builder indexes this map by app, so its sentinel must be a map.
    crowdsec_vars["crowdsec_k8s_sidecar_agents"] = {role: sentinel}
    crowdsec_vars["k8s_built_image_tags"] = {"crowdsec": sentinel}
    assert crowdsec_vars, (
        f"{role} names no CrowdSec variable — the sentinel proves nothing"
    )

    for template in _flagged_files(role):
        on = _render(role, template, **{_FLAGS[role]: True, **crowdsec_vars})
        off = _render(role, template, **{_FLAGS[role]: False, **crowdsec_vars})
        assert sentinel not in off, (
            f"{role}/{template} still reads a CrowdSec variable with {_FLAGS[role]} off"
        )
        if template in {
            _DEPLOYMENT,
            "dynamic.yaml",
            "static-config.yaml",
        }:
            assert sentinel in on, (
                f"{role}/{template} reads no CrowdSec variable even with the flag ON — "
                "the sentinel is not reaching this template, so the check above is inert"
            )


def test_no_entrypoint_references_the_middleware_once_it_is_gone() -> None:
    """A dangling reference here fails requests while leaving the pod healthy."""
    points = traefik_static_config()["entryPoints"]
    assert any("crowdsec" in m for m in points["http"]["http"]["middlewares"])
    assert any("crowdsec" in m for m in points["https"]["http"]["middlewares"])

    points = traefik_static_config({_FLAGS["traefik"]: False})["entryPoints"]
    # http's chain held crowdsec alone, so the key goes; https keeps its other two.
    assert "middlewares" not in points["http"]["http"]
    https_chain = points["https"]["http"]["middlewares"]
    assert not any("crowdsec" in m for m in https_chain)
    assert any("default-headers" in m for m in https_chain)
    assert any("compress" in m for m in https_chain)


# k8s_public_route and the bouncer must move together. The bouncer is read from the RENDERED output,
# because the template text names it whatever the flag says.


def has_bouncer(overrides: dict | None = None) -> bool:
    """Whether the rendered Traefik both DECLARES the bouncer and ATTACHES it.

    A declared middleware nothing attaches protects nothing.
    """
    dynamic = render_role_template("traefik", "dynamic.yaml", overrides)
    declared = any(
        "crowdsecLapiKeyFile" in str(doc)
        for doc in yaml_fast.safe_load_all(dynamic)
        if doc is not None
    )
    config = traefik_static_config(overrides)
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


def test_the_bouncer_reading_follows_the_flag() -> None:
    assert has_bouncer() is True
    assert has_bouncer({"traefik_k8s_manage_crowdsec": False}) is False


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
