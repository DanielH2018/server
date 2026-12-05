"""navidrome lists its route only when it has pods, and the armed prune deletes it when not.

Traefik's kubernetescrd provider re-reads every IngressRoute on each config refresh and logs
`no servers found for homelab/navidrome` whenever the EndpointSlice behind one is empty. With
the workload parked at `navidrome_k8s_replicas: 0` that fired every ~20s forever and buried
every other router error in the traefik log.

Both halves are tested because either alone is only half a retirement: dropping the name
leaves the live IngressRoute serving unless the role arms `manifests_prune`, since
`kubectl apply` only adds and updates.
"""

from _helpers import K8S_ROLES
from lib import yaml_fast
from lib.json_types import as_list, as_object
from lib.k8s_roles import MANIFESTS_PRUNE_DEFAULT
from lib.render_context import render_context
from renderer.renderer_lib.task_inputs import render_defaults


from lib.guard_jinja_env import register_ansible_filters
from lib.k8s_roles import k8s_entries

from lib.k8s_yaml import install_lookup
from lib.render_guard import make_env
from lib.repo_paths import SHARED_TPL

ROLE = K8S_ROLES / "navidrome"


def _render(template: str) -> str:
    ctx = render_context(
        ROLE, overrides={"container_item": k8s_entries()["navidrome"]}, strict=True
    )
    env = make_env([ROLE / "templates", SHARED_TPL])
    install_lookup(env, ctx)
    register_ansible_filters(env)
    return env.get_template(template).render(**ctx)


def _routes() -> dict[str, dict]:
    docs: list[dict] = [
        as_object(d, "ingressroute.yaml")
        for d in yaml_fast.safe_load_all(_render("ingressroute.yaml.j2"))
        if d
    ]
    return {d["metadata"]["name"]: d for d in docs}


def test_the_route_renders_when_navidrome_has_a_pod():
    """The accept half: the template always renders the route, and the list carries the gate.

    Raising the replica count is the documented way to bring the workload back, and the route
    it lists must then be a real one.
    """
    routes = _routes()
    # One object per host, plus the public name's Subsonic API bypass.
    assert list(routes) == ["navidrome", "navidrome-public", "navidrome-public-rest"]
    for route in routes.values():
        assert route["kind"] == "IngressRoute"
        assert route["spec"]["routes"], "an IngressRoute with no routes matches nothing"


def test_navidrome_trusts_no_user_header_while_rest_skips_authelia():
    """Navidrome honours its reverse-proxy user header on /rest/ too.

    With /rest/ unauthenticated at the edge, enabling that header would let any caller name
    any user, so the deployment must not set either reverse-proxy switch.
    """
    deployments: list[dict] = [
        as_object(d, "deployment.yaml")
        for d in yaml_fast.safe_load_all(_render("deployment.yaml.j2"))
        if d
    ]
    [deployment] = deployments
    [container] = deployment["spec"]["template"]["spec"]["containers"]
    env = {e["name"] for e in container["env"]}
    assert not env & {"ND_REVERSEPROXYWHITELIST", "ND_REVERSEPROXYUSERHEADER"}, env


def test_external_services_send_no_telemetry_and_skip_last_fm():
    """ND_ENABLEEXTERNALSERVICES also turns on the insights collector and the Last.fm agent.

    Only ListenBrainz and Deezer were asked for, so both of the others stay off explicitly.
    """
    deployments: list[dict] = [
        as_object(d, "deployment.yaml")
        for d in yaml_fast.safe_load_all(_render("deployment.yaml.j2"))
        if d
    ]
    [deployment] = deployments
    [container] = deployment["spec"]["template"]["spec"]["containers"]
    env = {e["name"]: e.get("value") for e in container["env"]}
    assert env["ND_ENABLEEXTERNALSERVICES"] == "true"
    assert env["ND_ENABLEINSIGHTSCOLLECTOR"] == "false"
    assert env["ND_LASTFM_ENABLED"] == "false"


def test_the_caches_live_on_an_emptydir_not_the_backed_up_claim():
    """Navidrome's artwork and transcoding caches rewrite themselves.

    On the Longhorn claim every rewritten block ships in the weekly B2 backup, so the cache
    folder must be a path an emptyDir serves.
    """
    deployments: list[dict] = [
        as_object(d, "deployment.yaml")
        for d in yaml_fast.safe_load_all(_render("deployment.yaml.j2"))
        if d
    ]
    [deployment] = deployments
    pod = deployment["spec"]["template"]["spec"]
    [container] = pod["containers"]
    env = {e["name"]: e.get("value") for e in container["env"]}
    mounts = {m["mountPath"]: m["name"] for m in container["volumeMounts"]}
    volumes = {v["name"]: v for v in pod["volumes"]}
    cache_volume = volumes[mounts[env["ND_CACHEFOLDER"]]]
    assert "emptyDir" in cache_volume, cache_volume


def _manifests_files(replicas: int) -> list[str]:
    expr = render_defaults(ROLE)["manifests_files"]
    env = make_env([])
    files: list = as_list(
        yaml_fast.safe_load(
            env.from_string(expr)
            .render(navidrome_k8s_replicas=replicas)
            .replace("'", '"')
        ),
        "manifests_files",
    )
    return files


def test_the_route_is_listed_only_while_navidrome_has_a_pod():
    """The reject half: a parked role names no route, so the prune deletes the live one."""
    assert "ingressroute.yaml" in _manifests_files(1)
    assert "ingressroute.yaml" not in _manifests_files(0)
    # The prune needs something to keep, and the workload itself must stay listed.
    assert {"deployment.yaml", "service.yaml"} <= set(_manifests_files(0))


def test_the_role_arms_the_prune_that_deletes_the_parked_route():
    """Dropping a name from manifests_files deletes nothing unless the prune is armed."""
    assert render_defaults(ROLE).get("manifests_prune", MANIFESTS_PRUNE_DEFAULT) is True
