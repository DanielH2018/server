"""The plain Job that Flux applies: a script in a ConfigMap, run once under nobody.

A role's `verify(ctx)` writes its verify and post-apply mutation Jobs with `digest_job`, and
the token-less ServiceAccount they run as with `verify_sa`. `k8s/templates/digest-job.yml.j2`
holds the same shapes for the roles that still render templates.
`scripts/renderer/tests/builder/test_builder_job_shapes_match_templates.py` holds each function
to its template.

`digest_job` names the ConfigMap and the Job by a digest of what it is handed, so it lives
outside `renderer.builders`. A call to it is no library shape, so
`renderer.builders.secret_uses` refuses a secret a role's builder hands it.

The render context of `verify(ctx)` carries `flux_job_image`, the image every such Job runs,
and `flux_job_connect` and `flux_job_verify`, the text of the two helpers a script imports.
"""

import copy
from collections.abc import Mapping, Sequence

from renderer.builders import workload
from renderer.builders.role import Context, Manifest
from renderer.renderer_lib.digest8 import configmap_digest8, job_spec_digest8

VERIFY_KIND = {"homelab/job-kind": "verify"}
NOBODY = {
    "runAsNonRoot": True,
    "runAsUser": 65534,
    "runAsGroup": 65534,
    "seccompProfile": {"type": "RuntimeDefault"},
}
JOB_RESOURCES = {
    "requests": {"cpu": "10m", "memory": "32Mi"},
    "limits": {"memory": "64Mi"},
}


def digest_job(
    ctx: Context,
    name: str,
    script: str,
    script_text: str,
    head: Mapping[str, int],
    env: Sequence[Manifest],
    *,
    sa: str | None = None,
    configmap: str | None = None,
    container: str = "verify",
    annotations: Mapping[str, str] | None = None,
    verify_legs: bool = False,
    token: bool = False,
    pod_security: Manifest | None = None,
    resources: Manifest | None = None,
    volumes: Sequence[tuple[Manifest, Manifest]] = (),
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
        configmap: The ConfigMap's name before the digest. None for `name`.
        container: The container's name. The script mounts at `/<container>`.
        annotations: The Job's annotations, `homelab/job-kind` among them.
        verify_legs: Carry `flux_job_verify.py` beside the script, for a script that
            imports the shared control and isolation legs.
        token: Mount the ServiceAccount's token, for a script that calls the Kubernetes
            API with the grant its own `sa` holds.
        pod_security: The pod's `securityContext`. None runs it as nobody.
        resources: The container's `resources`.
        volumes: Each further pod volume, paired with the container's mount of it.
    """
    sa = sa or name
    namespace = ctx["k8s_namespace"]
    data = {script: script_text, "flux_job_connect.py": ctx["flux_job_connect"]}
    if verify_legs:
        data["flux_job_verify.py"] = ctx["flux_job_verify"]
    data = dict(sorted(data.items()))
    configmap = f"{configmap or name}-{configmap_digest8({'data': data})}"
    spec = {
        **head,
        "template": {
            "metadata": {"labels": {"app": sa}},
            "spec": {
                "serviceAccountName": sa,
                **({} if token else {"automountServiceAccountToken": False}),
                "restartPolicy": "Never",
                "enableServiceLinks": False,
                "securityContext": copy.deepcopy(pod_security or NOBODY),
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
                        "resources": copy.deepcopy(resources or JOB_RESOURCES),
                        "securityContext": workload.hardened_security_context(),
                        "volumeMounts": [
                            {
                                "name": "script",
                                "mountPath": f"/{container}",
                                "readOnly": True,
                            },
                            *(mount for _, mount in volumes),
                        ],
                    }
                ],
                "volumes": [
                    {"name": "script", "configMap": {"name": configmap}},
                    *(volume for volume, _ in volumes),
                ],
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
                "annotations": dict(annotations or VERIFY_KIND),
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
