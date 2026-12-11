"""sonarr, radarr and lidarr render their Deployment from one shared body, not from copies.

`scripts/renderer/builders/servarr.py:deployment` carries the body the three roles share: one
library manager, one exportarr sidecar, a config PVC at /config and the media tree at /data.
Every difference between the roles is either a name derived from the app or a value the role
holds in `defaults/main.yml`. Copies of that body are where a field drifts: the pod that gets
the next probe tuning is whichever one the author had open.

prowlarr is deliberately NOT a caller: no media mount, no DOCKER_MODS, no startupProbe, plus a
node affinity the others do not carry. `servarr.py`'s module docstring says why.

Run: uv run pytest tests/k8s/workloads/test_arr_deployments_share_one_macro.py
"""

from _helpers import K8S_ROLES
from _k8s_render import rendered_docs

from lib.repo_paths import BUILDER_FILE

CALLERS = ("lidarr", "radarr", "sonarr")


def test_the_shared_body_sets_the_shell_fields():
    """What the body's `spec_shell`/`pod_shell` calls put in each caller's Deployment.

    Read off the render, so a body that lost either call fails here as well as in the
    builder-shape census.
    """
    rendered = {
        role: doc
        for role, tpl, doc in rendered_docs()
        if role in CALLERS and tpl == "deployment.yaml" and doc["kind"] == "Deployment"
    }
    assert set(rendered) == set(CALLERS), (
        f"rendered arr Deployments: {sorted(rendered)}"
    )
    for role, doc in rendered.items():
        strategy = doc["spec"]["strategy"]["type"]
        assert strategy == "Recreate", (
            f"{role} renders strategy {strategy!r}, not the Recreate the body's "
            "spec_shell call sets"
        )
        priority = doc["spec"]["template"]["spec"].get("priorityClassName")
        assert priority == "homelab-standard", (
            f"{role} renders priorityClassName {priority!r}, not the homelab-standard the "
            "body's pod_shell call sets"
        )


def test_every_arr_role_calls_the_shared_body():
    offenders = [
        role
        for role in CALLERS
        if "servarr.deployment(" not in (K8S_ROLES / role / BUILDER_FILE).read_text()
    ]
    assert offenders == [], (
        f"these roles must render from servarr.deployment(): {offenders}"
    )
