"""Traefik loads every plugin from a ConfigMap, and the names each one needs agree.

So the traefik container downloads nothing at start. Four names
have to agree for a local plugin to load, and every package its source imports has to be
mounted. A mistake in either renders and applies cleanly, passes `--dry-run`, and at startup
disables EVERY plugin, which is a whole-edge 404. docs/edge/traefik-plugins-and-startup.md has
both failures as measured.

Checked on the rendered manifests, laid out as the traefik container sees `/plugins-local`.
"""

import base64
import hashlib
import json
import re
from functools import cache
from pathlib import PurePosixPath

import pytest

from lib import yaml_fast
from lib.json_types import as_object
from lib.repo_paths import K8S_ROLES

from _k8s_render import (
    render_texts,
    rendered_role_docs,
    rendered_role_texts,
    traefik_static_config,
)

BOUNCER = K8S_ROLES / "traefik" / "files" / "plugins" / "crowdsec-bouncer"
BOUNCER_MODULE = "github.com/maxlerebourg/crowdsec-bouncer-traefik-plugin"
REALIP_MODULE = "homelab/cloudflarerealip"
STRIP_MODULE = "homelab/sessionstrip"
_IMPORT = re.compile(
    r'^(?:import)?[ \t]*(?:[\w.]+[ \t]+)?"([^"\s]+)"[ \t]*$', re.MULTILINE
)


@cache
def _texts(crowdsec: bool) -> tuple[tuple[str, str, str], ...]:
    if crowdsec:
        return rendered_role_texts("traefik")
    off = {"traefik_k8s_manage_crowdsec": False}
    return render_texts(off, only=frozenset({"traefik"}))


def _docs(kind: str, crowdsec: bool = True) -> dict[str, dict]:
    docs: list[dict] = [
        as_object(doc, "traefik's render")
        for _role, _file, text in _texts(crowdsec)
        for doc in yaml_fast.safe_load_all(text)
        if doc is not None
    ]
    return {doc["metadata"]["name"]: doc for doc in docs if doc["kind"] == kind}


@cache
def _plugins_local(crowdsec: bool = True) -> dict[PurePosixPath, bytes]:
    """Each file below the traefik container's `/plugins-local`, by its path there."""
    pod = _docs("Deployment", crowdsec)["traefik"]["spec"]["template"]["spec"]
    edge = next(c for c in pod["containers"] if c["name"] == "traefik")
    volume = next(
        m["name"] for m in edge["volumeMounts"] if m["mountPath"] == "/plugins-local"
    )
    sources = next(v for v in pod["volumes"] if v["name"] == volume)["projected"][
        "sources"
    ]
    configmaps = _docs("ConfigMap", crowdsec)
    tree = {}
    for source in (s["configMap"] for s in sources):
        configmap = configmaps[source["name"]]
        held = {k: v.encode() for k, v in configmap.get("data", {}).items()} | {
            k: base64.b64decode(v) for k, v in configmap.get("binaryData", {}).items()
        }
        items = {i["key"]: i["path"] for i in source["items"]}
        assert set(items) == set(held), f"{source['name']}: a key is not mounted"
        tree |= {PurePosixPath(path): held[key] for key, path in items.items()}
    return tree


def unmounted_imports(module: str, tree: dict[PurePosixPath, bytes]) -> list[str]:
    """Each package `module`'s Go files import that `tree` holds no directory for.

    Yaegi looks in the module's own `vendor/`, then below `src/`. A standard-library path has no
    dot in its first element, and Traefik carries those packages.
    """
    src, packages = PurePosixPath("src"), {path.parent for path in tree}
    return sorted(
        f"{path} imports {name}"
        for path, body in tree.items()
        if path.suffix == ".go" and path.is_relative_to(src / module)
        for name in _IMPORT.findall(body.decode())
        if "." in name.split("/")[0]
        and not packages & {src / module / "vendor" / name, src / name}
    )


def test_every_middleware_plugin_ships_with_the_pod() -> None:
    """A plugin a Middleware names and `localPlugins` lacks is a download or an invalid type."""
    used = {
        name
        for doc in _docs("Middleware").values()
        for name in doc["spec"].get("plugin", {})
    }
    local = traefik_static_config()["experimental"]["localPlugins"]
    assert {name: entry["moduleName"] for name, entry in local.items()} == {
        "bouncer": BOUNCER_MODULE,
        "cloudflarerealip": REALIP_MODULE,
        "sessionstrip": STRIP_MODULE,
    }
    assert used == set(local)


def test_without_crowdsec_the_cookie_strip_still_ships() -> None:
    """A route that names a plugin Traefik did not load answers 404, whatever the switch."""
    static = traefik_static_config({"traefik_k8s_manage_crowdsec": False})
    assert static["experimental"]["localPlugins"] == {
        "sessionstrip": {"moduleName": STRIP_MODULE}
    }
    assert "session-strip" in _docs("Middleware", crowdsec=False)
    assert {path.parent for path in _plugins_local(crowdsec=False)} == {
        PurePosixPath("src") / STRIP_MODULE
    }


@pytest.mark.parametrize("module", [BOUNCER_MODULE, REALIP_MODULE, STRIP_MODULE])
def test_a_plugin_is_mounted_where_its_module_name_points(module: str) -> None:
    tree, root = _plugins_local(), PurePosixPath("src") / module
    manifest: dict = as_object(
        yaml_fast.safe_load(tree[root / ".traefik.yml"]), ".traefik.yml"
    )
    assert manifest["import"].startswith(module), (manifest["import"], module)
    package = manifest["import"].rsplit("/", 1)[-1].replace("-", "_")
    sources = [
        body
        for path, body in tree.items()
        if path.parent == root and path.suffix == ".go"
    ]
    assert sources
    for body in sources:
        assert re.search(rf"^package {package}\b", body.decode(), re.MULTILINE)


def test_the_bouncer_is_mounted_byte_for_byte() -> None:
    """The mount is the pinned copy, whose bytes `vendor_manifest.py --check` holds."""
    root = PurePosixPath("src") / BOUNCER_MODULE
    mounted = {
        path.relative_to(root).as_posix(): body
        for path, body in _plugins_local().items()
        if path.is_relative_to(root)
    }
    assert mounted == {
        p.relative_to(BOUNCER).as_posix(): p.read_bytes()
        for p in BOUNCER.rglob("*")
        if p.is_file()
    }


def test_every_plugin_import_is_mounted_is_clean() -> None:
    for module in (BOUNCER_MODULE, REALIP_MODULE, STRIP_MODULE):
        assert unmounted_imports(module, _plugins_local()) == []


@pytest.mark.parametrize(
    "lost", ["pkg/ip", "vendor/github.com/leprosus/golang-ttl-map"]
)
def test_a_missing_package_is_flagged(lost: str) -> None:
    gone = PurePosixPath("src") / BOUNCER_MODULE / lost
    tree = {p: body for p, body in _plugins_local().items() if p.parent != gone}
    problems = unmounted_imports(BOUNCER_MODULE, tree)
    assert problems
    assert all(p.endswith(lost.removeprefix("vendor/")) for p in problems), problems


def test_a_bouncer_settings_change_rolls_traefik():
    """The bouncer keeps the settings it started with, so the pod template carries their digest."""
    template = _docs("Deployment")["traefik"]["spec"]["template"]
    settings = json.dumps(_docs("Middleware")["crowdsec"]["spec"], sort_keys=True)
    assert (
        template["metadata"]["annotations"]["checksum/bouncer"]
        == hashlib.sha256(settings.encode()).hexdigest()
    )


def test_the_strip_prefix_covers_every_cookie_authelia_sets() -> None:
    (secret,) = [
        doc
        for _role, _file, doc in rendered_role_docs("authelia")
        if doc["kind"] == "Secret" and doc["metadata"]["name"] == "authelia-config"
    ]
    config: dict = as_object(
        yaml_fast.safe_load(secret["stringData"]["configuration.yml"]),
        "configuration.yml",
    )
    session = config["session"]
    names = {session["name"], *(cookie["name"] for cookie in session["cookies"])}
    assert len(names) == 2
    plugin = _docs("Middleware")["session-strip"]["spec"]["plugin"]
    prefix = plugin["sessionstrip"]["prefix"]
    assert prefix
    assert all(name.startswith(prefix) for name in names), (prefix, names)
