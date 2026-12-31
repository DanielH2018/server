"""A Python server built on an image of packages alone runs its code from a ConfigMap.

The image holds the base and the pip packages, so a code edit builds nothing: the ConfigMap
changes, and the renderer's `checksum/restart` rolls the pod. Its builder lists the files by
hand, so a module the list leaves out crashes the pod at import.

Run: uv run pytest tests/services/apps/test_python_servers_mount_their_code.py
"""

import ast
import sys

import pytest

from _k8s_render import pod_spec, rendered_role_docs
from lib.import_closure import files_run, imports
from lib.repo_paths import K8S_ROLES, SCRIPTS

# Where a first-party import of one of these servers can come from.
ROOTS = [*sorted(K8S_ROLES.glob("*/files")), SCRIPTS / "lib"]


def _first_party_imports(source: str) -> set[str]:
    """The file name of each first-party module `source` imports."""
    found = set()
    for module, names in imports(SCRIPTS, ast.walk(ast.parse(source))):
        if module.partition(".")[0] in sys.stdlib_module_names:
            continue
        for name in names or [""]:
            _, files = files_run(module, [name], ROOTS) or (None, [])
            found |= {file.name for file in files}
    return found


@pytest.mark.parametrize(
    ("role", "script"),
    [("homelab-mcp", "app.py")],
)
def test_the_pod_runs_its_script_and_every_module_it_imports_from_the_configmap(
    role: str, script: str
) -> None:
    docs = {
        (doc["kind"], doc["metadata"]["name"]): doc
        for _role, _tpl, doc in rendered_role_docs(role)
    }
    data = docs["ConfigMap", f"{role}-script"]["data"]
    pod = pod_spec(docs["Deployment", role])
    (container,) = [c for c in pod["containers"] if c["name"] == role]
    (volume,) = [
        v["name"]
        for v in pod["volumes"]
        if v.get("configMap", {}).get("name") == f"{role}-script"
    ]

    assert container["command"] == ["python", f"/app/{script}"]
    assert {"name": volume, "mountPath": "/app", "readOnly": True} in container[
        "volumeMounts"
    ]
    assert script in data
    needed = set().union(*map(_first_party_imports, data.values()))
    assert needed <= set(data), f"imported and not shipped: {needed - set(data)}"
