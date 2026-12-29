"""navidrome's rendered Deployment: no trusted user header, and its caches off the claim."""

from _k8s_render import render_role_template
from lib import yaml_fast
from lib.json_types import as_object


def _docs(name: str) -> list[dict]:
    return [
        as_object(d, name)
        for d in yaml_fast.safe_load_all(render_role_template("navidrome", name))
        if d
    ]


def _container() -> dict:
    [deployment] = _docs("deployment.yaml")
    [container] = deployment["spec"]["template"]["spec"]["containers"]
    return container


def test_navidrome_trusts_no_user_header_while_rest_skips_authelia():
    """Navidrome honours its reverse-proxy user header on /rest/ too.

    With /rest/ unauthenticated at the edge, enabling that header would let any caller name
    any user. Navidrome 0.66 reads the ExtAuth names and still maps the two older ones to them.
    """
    env = {e["name"] for e in _container()["env"]}
    assert not env & {
        "ND_EXTAUTH_TRUSTEDSOURCES",
        "ND_EXTAUTH_USERHEADER",
        "ND_REVERSEPROXYWHITELIST",
        "ND_REVERSEPROXYUSERHEADER",
    }, env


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
