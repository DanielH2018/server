"""The plain Job that Flux applies: a script in a ConfigMap, run once under nobody.

A role's `verify(ctx)` writes its verify and post-apply mutation Jobs with `digest_job`, and
the token-less ServiceAccount they run as with `verify_sa`. `k8s/templates/digest-job.yml.j2`
holds the same shapes for the roles that still render templates.
`scripts/renderer/tests/builder/test_builder_job_shapes_match_templates.py` holds each function
to its template.

The render context of `verify(ctx)` carries `flux_job_image`, the image every such Job runs,
and `flux_job_connect` and `flux_job_verify`, the text of the two helpers a script imports.
"""

import hashlib
import json
from collections.abc import Mapping, Sequence

from renderer.builders.role import Context, Manifest
from renderer.builders.secret import plain
from renderer.renderer_lib.digest8 import configmap_digest8, job_spec_digest8

VERIFY_KIND = {"homelab/job-kind": "verify"}


def digest8(value: object) -> str:
    """The first 8 hex digits of the SHA-256 of `value` as sorted-key compact JSON.

    A Job that must run again whenever a workload changes puts this digest of the workload's
    documents in its spec. The digest reads the objects, so the layout of the text they are
    written as renames no Job.
    """
    text = json.dumps(plain(value), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()[:8]


def digest_job(
    ctx: Context,
    name: str,
    script: str,
    script_text: str,
    head: Mapping[str, int],
    env: Sequence[Manifest],
    *,
    sa: str | None = None,
    container: str = "verify",
    annotations: Mapping[str, str] = VERIFY_KIND,
    verify_legs: bool = False,
) -> list[Manifest]:
    """A script's ConfigMap and the Job that runs it, each named by a digest of its content.

    The ConfigMap's name ends in the digest of its data and the Job's in the digest of its
    spec, which names the ConfigMap. A Job's pod template is immutable, so a change to the
    script or the spec makes a Job with another name, and Flux runs it.

    Args:
        ctx: The render context of the role's `verify(ctx)`.
        name: The Job's and the ConfigMap's name before the digest.
        script: The script's file name: its ConfigMap key, and the file `python3` runs.
        script_text: The script.
        head: The spec's keys above `template`: `backoffLimit` and
            `activeDeadlineSeconds`.
        env: The container's env entries. `PYTHONDONTWRITEBYTECODE` follows them.
        sa: The ServiceAccount, which is also the pod's `app` label: the name a fence
            admits or refuses the Job's pod by. None for `name`.
        container: The container's name. The script mounts at `/<container>`.
        annotations: The Job's annotations, `homelab/job-kind` among them.
        verify_legs: Carry `flux_job_verify.py` beside the script, for a script that
            imports the shared control and isolation legs.
    """
    sa = sa or name
    namespace = ctx["k8s_namespace"]
    data = {script: script_text, "flux_job_connect.py": ctx["flux_job_connect"]}
    if verify_legs:
        data["flux_job_verify.py"] = ctx["flux_job_verify"]
    data = dict(sorted(data.items()))
    configmap = f"{name}-{configmap_digest8({'data': data})}"
    spec = {
        **head,
        "template": {
            "metadata": {"labels": {"app": sa}},
            "spec": {
                "serviceAccountName": sa,
                # The Job calls no Kubernetes API, so its pod holds no token.
                "automountServiceAccountToken": False,
                "restartPolicy": "Never",
                "enableServiceLinks": False,
                "securityContext": {
                    "runAsNonRoot": True,
                    "runAsUser": 65534,
                    "runAsGroup": 65534,
                    "seccompProfile": {"type": "RuntimeDefault"},
                },
                "containers": [
                    {
                        "name": container,
                        "image": ctx["flux_job_image"],
                        "imagePullPolicy": "IfNotPresent",
                        "command": ["python3", f"/{container}/{script}"],
                        "env": [
                            *env,
                            {"name": "PYTHONDONTWRITEBYTECODE", "value": "1"},
                        ],
                        "resources": {
                            "requests": {"cpu": "10m", "memory": "32Mi"},
                            "limits": {"memory": "64Mi"},
                        },
                        "securityContext": {
                            "allowPrivilegeEscalation": False,
                            "readOnlyRootFilesystem": True,
                            "capabilities": {"drop": ["ALL"]},
                        },
                        "volumeMounts": [
                            {
                                "name": "script",
                                "mountPath": f"/{container}",
                                "readOnly": True,
                            }
                        ],
                    }
                ],
                "volumes": [{"name": "script", "configMap": {"name": configmap}}],
            },
        },
    }
    return [
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {"name": configmap, "namespace": namespace},
            "data": data,
        },
        {
            "apiVersion": "batch/v1",
            "kind": "Job",
            "metadata": {
                "name": f"{name}-{job_spec_digest8({'spec': spec})}",
                "namespace": namespace,
                "annotations": dict(annotations),
            },
            "spec": spec,
        },
    ]


def verify_sa(ctx: Context, name: str) -> Manifest:
    """`name`'s ServiceAccount, with no Role and no token: a Job that calls no Kubernetes API."""
    return {
        "apiVersion": "v1",
        "kind": "ServiceAccount",
        "metadata": {"name": name, "namespace": ctx["k8s_namespace"]},
        "automountServiceAccountToken": False,
    }
