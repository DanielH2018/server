"""navidrome writes its route only when it has pods, and the armed prune deletes it when not.

Traefik's kubernetescrd provider re-reads every IngressRoute on each config refresh and logs
`no servers found for homelab/navidrome` whenever the EndpointSlice behind one is empty. With
the workload parked at `navidrome_k8s_replicas: 0` that fired every ~20s forever and buried
every other router error in the traefik log.

Both halves are tested because either alone is only half a retirement: dropping the file
leaves the live IngressRoute serving unless the Kustomization prunes.
"""

import shutil

import pytest

from _helpers import K8S_ROLES
from _k8s_render import render_role_template
from lib import yaml_fast
from lib.json_types import as_object
from lib.k8s_roles import role_defaults
from renderer.renderer_lib.cluster import render_tag
from renderer.renderer_lib.environment import RenderError
from renderer.shadow_diff import stub_vars

ROLE = K8S_ROLES / "navidrome"
PARKED = "navidrome_k8s_replicas: 0\n"
OMITTED = 'OMITTED_DEFAULTS = ["ingressroute.yaml"]\n'


def _docs(name: str) -> list[dict]:
    return [
        as_object(d, name)
        for d in yaml_fast.safe_load_all(render_role_template("navidrome", name))
        if d
    ]


def _routes() -> dict[str, dict]:
    return {d["metadata"]["name"]: d for d in _docs("ingressroute.yaml")}


def _container() -> dict:
    [deployment] = _docs("deployment.yaml")
    [container] = deployment["spec"]["template"]["spec"]["containers"]
    return container


def _parked_render(tmp_path, parked: str, constant: str = "") -> dict[str, str]:
    """The files of a copy of the role with `parked` in its defaults and `constant` in its builder."""
    roles = tmp_path / "k8s" / "roles"
    shutil.copytree(ROLE, roles / "navidrome")
    defaults = roles / "navidrome" / "defaults" / "main.yml"
    text = defaults.read_text().replace("navidrome_k8s_replicas: 1\n", "")
    defaults.write_text(text + parked)
    with (roles / "navidrome" / "builder.py").open("a") as builder:
        builder.write(constant)
    return render_tag("navidrome", stub_vars(), roles=roles).files


def test_the_route_renders_when_navidrome_has_a_pod():
    """The accept half: with a pod, the role writes a real route.

    Raising the replica count is the documented way to bring the workload back, and the route
    it writes must then be a real one.
    """
    routes = _routes()
    # One object per host, plus the public name's Subsonic API bypass.
    assert list(routes) == ["navidrome", "navidrome-public", "navidrome-public-rest"]
    for route in routes.values():
        assert route["kind"] == "IngressRoute"
        assert route["spec"]["routes"], "an IngressRoute with no routes matches nothing"


@pytest.mark.parametrize("parked", [PARKED, 'navidrome_k8s_replicas: "0"\n'])
def test_a_parked_navidrome_renders_no_route(tmp_path, parked):
    """The reject half: a parked role writes no route, so the prune deletes the live one.

    A quoted count parks it too, as the `| int` of a Jinja expression would.
    """
    # fact: k8s/roles/navidrome/CLAUDE.md#Parking it again
    files = _parked_render(tmp_path, parked, OMITTED)
    assert "ingressroute.yaml" not in files
    # The prune needs something to keep, and the workload itself must stay.
    assert {"deployment.yaml", "service.yaml"} <= set(files)


def test_a_parked_navidrome_that_still_earns_its_route_is_refused(tmp_path):
    """The entry's hostname earns the route, so parking without the exclusion fails loudly."""
    # fact: k8s/roles/navidrome/CLAUDE.md#Notable
    with pytest.raises(RenderError, match=r"earns \['ingressroute.yaml'\]"):
        _parked_render(tmp_path, PARKED)


def test_flux_prunes_the_role_so_the_parked_route_is_deleted():
    """Dropping a file deletes nothing unless the Kustomization prunes."""
    defaults, problems = role_defaults(["navidrome"])
    assert problems == []
    assert defaults["navidrome"].prune is True


def test_navidrome_trusts_no_user_header_while_rest_skips_authelia():
    """Navidrome honours its reverse-proxy user header on /rest/ too.

    With /rest/ unauthenticated at the edge, enabling that header would let any caller name
    any user, so the deployment must not set either reverse-proxy switch.
    """
    env = {e["name"] for e in _container()["env"]}
    assert not env & {"ND_REVERSEPROXYWHITELIST", "ND_REVERSEPROXYUSERHEADER"}, env


def test_external_services_send_no_telemetry_and_skip_last_fm():
    """ND_ENABLEEXTERNALSERVICES also turns on the insights collector and the Last.fm agent.

    Only ListenBrainz and Deezer were asked for, so both of the others stay off explicitly.
    """
    env = {e["name"]: e.get("value") for e in _container()["env"]}
    assert env["ND_ENABLEEXTERNALSERVICES"] == "true"
    assert env["ND_ENABLEINSIGHTSCOLLECTOR"] == "false"
    assert env["ND_LASTFM_ENABLED"] == "false"


def test_the_caches_live_on_an_emptydir_not_the_backed_up_claim():
    """Navidrome's artwork and transcoding caches rewrite themselves.

    On the Longhorn claim every rewritten block ships in the weekly B2 backup, so the cache
    folder must be a path an emptyDir serves.
    """
    [deployment] = _docs("deployment.yaml")
    pod = deployment["spec"]["template"]["spec"]
    container = _container()
    env = {e["name"]: e.get("value") for e in container["env"]}
    mounts = {m["mountPath"]: m["name"] for m in container["volumeMounts"]}
    volumes = {v["name"]: v for v in pod["volumes"]}
    cache_volume = volumes[mounts[env["ND_CACHEFOLDER"]]]
    assert "emptyDir" in cache_volume, cache_volume
