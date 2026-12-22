"""The plain Job that Flux applies: a script in a ConfigMap, run once under nobody.

A role's `verify(ctx)` or `precheck(ctx)` writes its Jobs with `digest_job`, and the
token-less ServiceAccount they run as with `verify_sa`. A Job whose pod `digest_job` cannot
shape, such as one whose `app` label is not its ServiceAccount, builds its spec from
`script_container` and names it and its ConfigMap with `script_configmap` and `named_job`.
`roll_digest8` is the digest a Job carries to run again whenever its role's pod rolls.

These name a ConfigMap and a Job by a digest of what they are handed. A digest of text that
holds a secret differs between the two builds of `renderer.builders.isolation.run_builder`,
so the render refuses a role that hands one.

The render context of `verify(ctx)` and `precheck(ctx)` carries `flux_job_image`, the image
every such Job runs, and `flux_job_connect`, `flux_job_kube`, `flux_job_parse` and
`flux_job_verify`, the text of the helpers a script imports.
"""

import copy
import hashlib
import json
from collections.abc import Mapping, Sequence
from pathlib import Path

from lib.role_files import cluster_vars_source_path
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
# The cluster CA a pod's token mount carries, which a script calling the API server trusts
# through `SSL_CERT_FILE`.
SERVICE_ACCOUNT_CA = "/var/run/secrets/kubernetes.io/serviceaccount/ca.crt"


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
    kube_client: bool = False,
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
        kube_client: Carry `flux_job_kube.py` beside the script, for a script that imports
            the shared API client.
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
    if kube_client:
        data["flux_job_kube.py"] = ctx["flux_job_kube"]
    scripts = script_configmap(namespace, configmap or name, data)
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
                    script_container(
                        ctx,
                        container,
                        f"/{container}",
                        script,
                        env,
                        resources=resources,
                        mounts=[mount for _, mount in volumes],
                    )
                ],
                "volumes": [
                    {
                        "name": "script",
                        "configMap": {"name": scripts["metadata"]["name"]},
                    },
                    *(volume for volume, _ in volumes),
                ],
            },
        },
    }
    return [scripts, named_job(namespace, name, spec, dict(annotations or VERIFY_KIND))]


def script_container(
    ctx: Context,
    name: str,
    script_dir: str,
    script: str,
    env: Sequence[Manifest],
    *,
    resources: Manifest | None = None,
    mounts: Sequence[Manifest] = (),
) -> Manifest:
    """The container that runs `python3 <script_dir>/<script>` from the `script` volume.

    Args:
        ctx: The render context, which carries `flux_job_image`.
        name: The container's name.
        script_dir: Where the `script` volume, the script's ConfigMap, mounts.
        script: The script's file name in that ConfigMap.
        env: The container's env entries. `PYTHONDONTWRITEBYTECODE` follows them.
        resources: The container's `resources`.
        mounts: Each further volume mount, after the script's.
    """
    return {
        "name": name,
        "image": ctx["flux_job_image"],
        "imagePullPolicy": "IfNotPresent",
        "command": ["python3", f"{script_dir}/{script}"],
        "env": [*env, {"name": "PYTHONDONTWRITEBYTECODE", "value": "1"}],
        "resources": copy.deepcopy(resources or JOB_RESOURCES),
        "securityContext": workload.hardened_security_context(),
        "volumeMounts": [
            {"name": "script", "mountPath": script_dir, "readOnly": True},
            *mounts,
        ],
    }


def script_configmap(namespace: str, name: str, data: Mapping[str, str]) -> Manifest:
    """The ConfigMap of a Job's scripts, named `<name>-<digest8 of its data>`.

    The Job's spec names the ConfigMap, so a script change renames the Job too (D5,
    *Script delivery*).
    """
    data = dict(sorted(data.items()))
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {
            "name": f"{name}-{configmap_digest8({'data': data})}",
            "namespace": namespace,
        },
        "data": data,
    }


def named_job(
    namespace: str, name: str, spec: Manifest, annotations: Mapping[str, str]
) -> Manifest:
    """The Job of `spec`, named `<name>-<digest8 of spec>`.

    A Job's pod template is immutable, so a spec change makes a Job with another name, and
    Flux runs it (`docs/deploy/flux-deploy-plane.md`, *The Job census*).
    """
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {
            "name": f"{name}-{job_spec_digest8({'spec': spec})}",
            "namespace": namespace,
            "annotations": dict(annotations),
        },
        "spec": spec,
    }


def roll_digest8(
    ctx: Context, documents: Sequence[Manifest], secrets: Sequence[Manifest]
) -> str:
    """A digest of a pod's roll inputs, the ones `checksum/restart` hashes under Flux.

    `documents` are the role's objects the pod reads, and `secrets` the Secrets it mounts, as
    `ctx["manifests_documents"]` holds them: with each secret value as Flux's `${key}`. The
    `cluster-vars.source` line of each key a Secret reads joins the hash. The line holds a
    digest of the key's ciphertext, so a rotation renames the Job and no value enters the
    hash.
    """
    secret_text = json.dumps(secrets, sort_keys=True, separators=(",", ":"))
    lines = [
        line
        for line in _cluster_vars_lines(ctx)
        if "${" + line.split()[0] + "}" in secret_text
    ]
    plain = json.dumps(documents, sort_keys=True, separators=(",", ":"))
    text = plain + "".join(lines) + secret_text
    return hashlib.sha256(text.encode()).hexdigest()[:8]


def key_ciphertext_digest(ctx: Context, key: str) -> str:
    """The `cluster-vars.source` digest of `key`'s ciphertext, or "" when it lists no `key`.

    A Job that carries it in its spec is renamed by a rotation of `key`, and no value enters
    the spec.
    """
    found = [
        line.split()[1] for line in _cluster_vars_lines(ctx) if line.split()[0] == key
    ]
    return found[-1] if found else ""


def _cluster_vars_lines(ctx: Context) -> list[str]:
    """Each key line of `cluster-vars.source`: `<key> <sha256 of its ciphertext> ...`."""
    source = cluster_vars_source_path(Path(ctx["role_path"])).read_text()
    return [line for line in source.splitlines() if line and not line.startswith("#")]


def verify_sa(ctx: Context, name: str) -> Manifest:
    """`name`'s ServiceAccount, with no Role and no token: a Job that calls no Kubernetes API."""
    return {
        "apiVersion": "v1",
        "kind": "ServiceAccount",
        "metadata": {"name": name, "namespace": ctx["k8s_namespace"]},
        "automountServiceAccountToken": False,
    }
