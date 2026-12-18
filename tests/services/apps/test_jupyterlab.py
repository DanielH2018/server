"""jupyterlab: the LAN-only notebook server that reads sports-db as its read-only role.

Run: uv run pytest tests/services/apps/test_jupyterlab.py
"""

import ast
import json
import os
import stat
import sys
from pathlib import Path

from _k8s_render import pod_spec, rendered_role_docs
from lib.proc_testing import fake_bin, run
from lib.repo_paths import K8S_ROLES, SHARED_TPL
from renderer.renderer_lib.environment import renderer_env
from renderer.renderer_lib.images import render_images
from renderer.shadow_diff import stub_vars

NOTEBOOKS = K8S_ROLES / "jupyterlab" / "files" / "notebooks"


def _docs(kind: str) -> list[dict]:
    return [
        doc for _, _, doc in rendered_role_docs("jupyterlab") if doc.get("kind") == kind
    ]


def test_every_route_is_the_lan_name_behind_authelia():
    # fact: k8s/roles/jupyterlab/CLAUDE.md#The route is LAN-only and two_factor
    routes = [route for doc in _docs("IngressRoute") for route in doc["spec"]["routes"]]

    assert routes
    for route in routes:
        assert route["match"].startswith("Host(`jupyter.local."), route["match"]
        assert {"name": "authelia"} in route["middlewares"]


def test_every_route_deletes_the_authorization_header_before_authelia_reads_it():
    # fact: k8s/roles/jupyterlab/CLAUDE.md#The route is LAN-only and two_factor
    routes = [route for doc in _docs("IngressRoute") for route in doc["spec"]["routes"]]
    strips = {
        doc["metadata"]["name"]
        for doc in _docs("Middleware")
        if doc["spec"]["headers"]["customRequestHeaders"] == {"Authorization": ""}
    }

    assert routes
    assert strips
    for route in routes:
        names = [middleware["name"] for middleware in route["middlewares"]]
        [strip] = [name for name in names if name in strips]
        assert names.index(strip) < names.index("authelia"), names


def test_the_pod_reads_the_store_as_sports_reader():
    # fact: k8s/roles/jupyterlab/CLAUDE.md#The kernel reads sports-db as `sports_reader`
    [deployment] = _docs("Deployment")
    [container] = pod_spec(deployment)["containers"]
    env = {item["name"]: item for item in container["env"]}
    [secret] = _docs("Secret")

    assert env["PGHOST"]["value"] == "sports-db"
    assert env["PGDATABASE"]["value"] == "sports"
    assert env["PGUSER"]["value"] == "sports_reader"
    assert env["PGPASSWORD"]["valueFrom"]["secretKeyRef"] == {
        "name": "jupyterlab",
        "key": "PGPASSWORD",
    }
    assert secret["metadata"]["name"] == "jupyterlab"
    assert set(secret["stringData"]) == {"PGPASSWORD"}


def _start(script: str, root: Path, stub_bin: Path) -> str:
    """Runs the pod's start script under `root`, and returns the token `jupyter` received."""
    received = root / "received"
    run(
        ["/bin/sh", "-c", script.replace("/home/notebook", str(root))],
        env={**os.environ, "OUT": str(received)},
        stub_bin=stub_bin,
        check=True,
    )
    return received.read_text()


def test_the_pod_makes_its_jupyter_token_once_and_passes_it_by_env(tmp_path):
    # fact: k8s/roles/jupyterlab/CLAUDE.md#The route is LAN-only and two_factor
    [deployment] = _docs("Deployment")
    [container] = pod_spec(deployment)["containers"]
    shell, flag, script = container["command"]
    stub_bin = fake_bin(
        tmp_path / "bin",
        python=f'#!/bin/sh\nexec {sys.executable} "$@"\n',
        jupyter='#!/bin/sh\nprintf %s "$JUPYTER_TOKEN" > "$OUT"\n',
    )
    root = tmp_path / "notebook"
    (root / "work").mkdir(parents=True)

    first = _start(script, root, stub_bin)
    second = _start(script, root, stub_bin)
    token = root / "work" / ".jupyter" / "token"

    assert (shell, flag) == ("/bin/sh", "-c")
    assert len(first) == 64
    assert second == first == token.read_text().strip()
    assert stat.S_IMODE(token.stat().st_mode) == 0o600
    assert first not in script


def test_the_notebook_image_installs_the_sports_stack_the_task_image_does():
    # fact: k8s/roles/jupyterlab/CLAUDE.md#The image shares the sports DAGs' Python stack
    # fact: k8s/roles/airflow/CLAUDE.md#How the role is built: four Deployments, DAGs baked into the image, three additive fences
    stack = (
        renderer_env(SHARED_TPL).get_template("Dockerfile-sports-python.j2").render()
    )
    images = render_images(stub_vars(), tags=["airflow", "jupyterlab"])

    assert "polars==" in stack
    assert stack.strip() in images["sports"].data["Dockerfile"]
    assert stack.strip() in images["jupyterlab"].data["Dockerfile"]


def test_the_notebook_image_carries_every_notebook_in_git():
    # fact: k8s/roles/jupyterlab/CLAUDE.md#Notebooks live in Git; the claim holds scratch work
    images = render_images(stub_vars(), tags=["jupyterlab"])
    in_git = {path.name for path in NOTEBOOKS.glob("*.ipynb")}

    assert "team_epa.ipynb" in in_git
    assert in_git <= images["jupyterlab"].data.keys()


def test_every_notebook_in_git_holds_python_that_parses():
    notebooks = sorted(NOTEBOOKS.glob("*.ipynb"))

    assert notebooks
    for path in notebooks:
        notebook = json.loads(path.read_text())
        assert notebook["nbformat"] == 4, path.name
        for cell in notebook["cells"]:
            if cell["cell_type"] == "code":
                ast.parse("".join(cell["source"]), filename=path.name)
