"""Each pod that mounts modules at nested paths must import from its rendered ConfigMaps.

The modules are packages under files/ (`bridge/`, `checks/`, `verdicts/`), but a ConfigMap key
cannot contain `/`, so each ships under a flat key (`checks_b2.py`) and the Deployment's
`items:` puts it back at its path (`checks/b2.py`). pytest imports from files/ on disk, where
the packages already exist, so a wrong `items:` path or a module the render leaves out is
green there and `ModuleNotFoundError` in the pod, on the one workload that cannot page about
its own failure.

This lays out a directory as the kubelet will and imports the entrypoint from it in a fresh
interpreter whose only sys.path entry is that directory. It is the check on
`lib.import_closure`, which chose the files, that does not go through `lib.import_closure`. The
two Longhorn jobs mount `lib/` the same way.

Run: uv run pytest tests/services/monitor_bridge/test_monitor_bridge_mount_layout.py
"""

import os
import subprocess
from lib.proc_testing import run
import sys
from pathlib import Path

import pytest

from _k8s_render import pod_spec, rendered_role_docs


def _mounted(role: str, volume: str) -> dict[str, str]:
    """Each file the role's rendered pod mounts for `volume`, by path, with its text.

    monitor-bridge projects one ConfigMap per module into the volume, and the others mount one
    ConfigMap, so this reads the items of either shape.
    """
    docs = [doc for _, _, doc in rendered_role_docs(role)]
    data = {
        doc["metadata"]["name"]: doc["data"]
        for doc in docs
        if doc.get("kind") == "ConfigMap"
    }
    (found,) = [
        vol
        for doc in docs
        if doc.get("kind") in ("Deployment", "CronJob")
        for vol in pod_spec(doc)["volumes"]
        if vol["name"] == volume
    ]
    maps = (
        [s["configMap"] for s in found["projected"]["sources"]]
        if "projected" in found
        else [found["configMap"]]
    )
    return {i["path"]: data[cm["name"]][i["key"]] for cm in maps for i in cm["items"]}


def _lay_out(app: Path, files: dict[str, str]) -> None:
    for path, text in files.items():
        target = app / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)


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


@pytest.mark.parametrize(
    ("role", "volume", "entrypoint"),
    [
        ("monitor-bridge", "monitor-bridge-script", "cli"),
        ("autofix-bridge", "autofix-bridge-script", "autofix"),
        ("longhorn-reconcile", "longhorn-reconcile-code", "longhorn_reconcile"),
        ("longhorn-seed", "longhorn-seed-code", "longhorn_seed"),
    ],
)
def test_the_mount_layout_imports(tmp_path, role, volume, entrypoint):
    app = tmp_path / "app"
    _lay_out(app, _mounted(role, volume))
    proc = _import_from(app, entrypoint)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize(
    ("path", "error"),
    [
        ("bridge/config.py", "No module named 'bridge.config'"),
        ("deploy_tools/forge_state.py", "cannot import name 'forge_state'"),
    ],
)
def test_a_module_missing_from_the_mount_is_caught(tmp_path, path, error):
    """Red-proof: the layout check fails when one shipped module never reaches /app."""
    app = tmp_path / "app"
    files = _mounted("monitor-bridge", "monitor-bridge-script")
    del files[path]
    _lay_out(app, files)
    proc = _import_from(app, "cli")
    assert proc.returncode != 0
    assert error in proc.stderr, proc.stderr
