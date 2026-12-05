"""The pod's `/app` — flat ConfigMap keys mounted back at nested paths — must import.

monitor-bridge's modules are packages under files/ (`bridge/`, `checks/`, `verdicts/`), but a
ConfigMap key cannot contain `/`, so each ships under a flat key (`checks_b2.py`) and the
Deployment's `items:` puts it back at its path (`checks/b2.py`). pytest sees none of that: it
imports from files/ on disk, where the packages already exist, so a wrong `items:` path or a
key that never made it into `monitor_bridge_modules` is green here and `ModuleNotFoundError`
in the pod, on the one workload that cannot page about its own failure.

WHAT THIS PINS, exactly: the RENDERED `items:` list against `monitor_bridge_modules`, and that
the result imports. The key half of the mapping is RE-DERIVED here (`m.replace("/", "_")`)
rather than read back from the rendered ConfigMaps;
`scripts/renderer/tests/manifests/test_renderer_monitor_bridge_script.py` holds those to the source
files. `tests/services/monitor_bridge/test_monitor_bridge_modules.py` is what keeps the ship list
itself honest against the tree.

This lays out a directory exactly as the RENDERED Deployment's `items:` says the kubelet will,
from the same source files the ConfigMaps embed, then imports the entrypoint (`cli`) from it in a
fresh interpreter whose only sys.path entry is that directory. That is the pod's import graph,
proven before the deploy. Both bridges are covered: autofix-bridge mounts the shared
`bridge/common.py` the same way.

Run: uv run pytest tests/services/monitor_bridge/test_monitor_bridge_mount_layout.py
"""

import os
import subprocess
from lib.proc_testing import run
from lib.render_guard import make_env
import sys
from pathlib import Path

import pytest

from _helpers import K8S_ROLES, load_yaml
from lib.json_types import as_object
from lib.repo_paths import SCRIPTS
from _k8s_render import rendered_docs

MONITOR_BRIDGE = K8S_ROLES / "monitor-bridge"
AUTOFIX_BRIDGE = K8S_ROLES / "autofix-bridge"


def _script_items(role: str, volume: str) -> list[tuple[str, str]]:
    """(key, path) pairs the rendered Deployment mounts for `volume`.

    monitor-bridge projects one ConfigMap per module into the volume, and autofix-bridge mounts
    one ConfigMap, so this reads the items of either shape.
    """
    for r, _, doc in rendered_docs():
        if r != role or doc.get("kind") != "Deployment":
            continue
        for vol in doc["spec"]["template"]["spec"]["volumes"]:
            if vol["name"] != volume:
                continue
            if "projected" in vol:
                maps = [s["configMap"] for s in vol["projected"]["sources"]]
            else:
                maps = [vol["configMap"]]
            return [(i["key"], i["path"]) for cm in maps for i in cm["items"]]
    raise AssertionError(f"{role}: no Deployment volume named {volume}")


def _monitor_bridge_modules() -> list[tuple[Path, str]]:
    """(root, path) for each shipped module: files/ for the role's own, scripts/ for the rest."""
    defaults: dict = as_object(
        load_yaml(MONITOR_BRIDGE / "defaults/main.yml"), "defaults/main.yml"
    )
    return [
        (MONITOR_BRIDGE / "files", m) for m in defaults["monitor_bridge_modules"]
    ] + [(SCRIPTS, m) for m in defaults["monitor_bridge_script_modules"]]


def _monitor_bridge_sources() -> dict[str, Path]:
    """Key -> source file, derived the way script-configmap.yaml.j2 derives it."""
    return {m.replace("/", "_"): root / m for root, m in _monitor_bridge_modules()}


def _autofix_bridge_sources() -> dict[str, Path]:
    defaults: dict = as_object(
        load_yaml(AUTOFIX_BRIDGE / "defaults/main.yml"), "defaults/main.yml"
    )
    modules = defaults["autofix_bridge_modules"]
    return {
        m["name"]: Path(
            make_env().from_string(m["src"]).render(role_path=str(AUTOFIX_BRIDGE))
        )
        for m in modules
    }


def _lay_out(app: Path, items, sources) -> None:
    for key, path in items:
        target = app / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(sources[key].read_bytes())


def _import_from(app: Path, module: str) -> subprocess.CompletedProcess:
    """`import <module>` with `app` as the ONLY sys.path entry, like `python /app/<entry>.py`.

    PYTHONPATH is dropped so pyproject's `pythonpath` cannot leak files/ in and resolve what
    the mount would not, and `-S` skips site-packages, whose editable-install `.pth` would put
    scripts/ on the path. The pod's image has only the standard library.
    """
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    return run(
        [
            sys.executable,
            "-S",
            "-c",
            # `-c` puts '' at sys.path[0] and `python /app/cli.py` puts /app there; same shape.
            f"import sys; sys.path[0] = sys.argv[1]; import {module}",
            str(app),
        ],
        env=env,
        cwd=app.parent,
    )


def test_monitor_bridge_items_agree_with_the_ship_list():
    """The two templates' derivations read one list; this pins that they still agree."""
    items = _script_items("monitor-bridge", "monitor-bridge-script")
    assert dict(items) == {m.replace("/", "_"): m for _, m in _monitor_bridge_modules()}
    assert all("/" not in key for key, _ in items), (
        "a ConfigMap key cannot contain a slash"
    )
    assert ("checks_b2.py", "checks/b2.py") in items, items


def test_monitor_bridge_mount_layout_imports(tmp_path):
    app = tmp_path / "app"
    _lay_out(
        app,
        _script_items("monitor-bridge", "monitor-bridge-script"),
        _monitor_bridge_sources(),
    )
    proc = _import_from(app, "cli")
    assert proc.returncode == 0, proc.stderr


def test_autofix_bridge_mount_layout_imports(tmp_path):
    app = tmp_path / "app"
    _lay_out(
        app,
        _script_items("autofix-bridge", "autofix-bridge-script"),
        _autofix_bridge_sources(),
    )
    proc = _import_from(app, "autofix")
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize(
    ("key", "error"),
    [
        ("bridge_config.py", "No module named 'bridge.config'"),
        ("deploy_tools_forge_state.py", "cannot import name 'forge_state'"),
        ("deploy_tools_promotion_window.py", "cannot import name 'promotion_window'"),
    ],
)
def test_a_module_missing_from_the_mount_is_caught(tmp_path, key, error):
    """Red-proof: the layout check fails when one shipped module never reaches /app.

    The `deploy_tools_*` modules come from scripts/, not files/, so they are the case a ship
    list of files/ alone would miss.
    """
    app = tmp_path / "app"
    items = [
        (k, p)
        for k, p in _script_items("monitor-bridge", "monitor-bridge-script")
        if k != key
    ]
    _lay_out(app, items, _monitor_bridge_sources())
    proc = _import_from(app, "cli")
    assert proc.returncode != 0
    assert error in proc.stderr, proc.stderr
