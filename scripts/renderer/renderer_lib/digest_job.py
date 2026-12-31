"""The plain Job that Flux applies: a script in a ConfigMap, run once, as nobody by default.

A role's `verify(ctx)` or `precheck(ctx)` writes its Jobs with `digest_job`. A Job whose pod
`digest_job` cannot shape, such as one of several that share a ConfigMap, builds its spec from
`script_container` and names it and its ConfigMap with `script_configmap` and `named_job`.
`roll_digest8` is the digest a Job carries to run again whenever its role's pod rolls.

These name a ConfigMap and a Job by a digest of what they are handed. A digest of text that
holds a secret differs between the two builds of `renderer.builders.isolation.run_builder`,
so the render refuses a role that hands one.

Every such Job runs `k8s_python_image`.
"""

import copy
import json
from collections.abc import Mapping, Sequence
from pathlib import Path

from lib import secret_store
from lib.k8s_objects import K8sObject
from lib.role_files import secrets_dir_of
from renderer.builders import workload
from renderer.builders.role import Context, Manifest
from renderer.renderer_lib.digest8 import (
    configmap_digest8,
    digest8,
    job_spec_digest8,
)
from renderer.renderer_lib.pod_names import pod_references, pod_template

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
# The cluster's own ConfigMap, which no render emits.
CLUSTER_OWNED = {("ConfigMap", "kube-root-ca.crt")}


def digest_job(
    ctx: Context,
    name: str,
    scripts: Mapping[str, str],
    head: Mapping[str, int],
    env: Sequence[Manifest],
    *,
    app: str | None = None,
    account: str | None = None,
    namespace: str | None = None,
    pod: Manifest | None = None,
    script_dir: str | None = None,
    configmap: str | None = None,
    container: str = "verify",
    annotations: Mapping[str, str] | None = None,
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
        scripts: What `renderer.builders.payload.role_scripts` returns: the script
            `python3` runs, then each module it imports.
        head: The spec's keys above `template`: `backoffLimit` and
            `activeDeadlineSeconds`.
        env: The container's env entries. `PYTHONDONTWRITEBYTECODE` follows them.
        app: The pod's `app` label, the name a fence admits or refuses the Job's pod by.
            None for `name`.
        account: The ServiceAccount whose token the pod mounts. None names no account and
            mounts no token.
        namespace: Where the Job runs. None for `k8s_namespace`.
        pod: Pod spec keys to add, such as an `affinity`.
        script_dir: Where the script mounts. None for `/<container>`.
        configmap: The ConfigMap's name before the digest. None for `name`.
        container: The container's name.
        annotations: The Job's annotations, `homelab/job-kind` among them.
        pod_security: The pod's `securityContext`. None runs it as nobody.
        resources: The container's `resources`.
        volumes: Each further pod volume, paired with the container's mount of it.
    """
    namespace = namespace or str(ctx["k8s_namespace"])
    code = script_configmap(namespace, configmap or name, scripts)
    spec = {
        **head,
        "template": {
            "metadata": {"labels": {"app": app or name}},
            "spec": {
                **(
                    {"serviceAccountName": account}
                    if account
                    else {"automountServiceAccountToken": False}
                ),
                "restartPolicy": "Never",
                "enableServiceLinks": False,
                "securityContext": copy.deepcopy(pod_security or NOBODY),
                "containers": [
                    script_container(
                        ctx,
                        container,
                        script_dir or f"/{container}",
                        next(iter(scripts)),
                        env,
                        resources=resources,
                        mounts=[mount for _, mount in volumes],
                    )
                ],
                "volumes": [
                    {
                        "name": "script",
                        "configMap": {"name": code["metadata"]["name"]},
                    },
                    *(volume for volume, _ in volumes),
                ],
                **(pod or {}),
            },
        },
    }
    return [code, named_job(namespace, name, spec, dict(annotations or VERIFY_KIND))]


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
        ctx: The render context.
        name: The container's name.
        script_dir: Where the `script` volume, the script's ConfigMap, mounts.
        script: The script's file name in that ConfigMap.
        env: The container's env entries. `PYTHONDONTWRITEBYTECODE` follows them.
        resources: The container's `resources`.
        mounts: Each further volume mount, after the script's.
    """
    return {
        "name": name,
        "image": ctx["k8s_python_image"],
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


def roll_digest8(ctx: Context, *files: str) -> str:
    """A digest of what rolls the pods of `files`, the inputs `checksum/restart` hashes.

    DECIDED: the inputs are the ones `checksum/restart` hashes under Flux
    (`scripts/renderer/renderer_lib/restart.py`), because the Deployment alone would miss an
    edit to a ConfigMap it mounts and a key rotation, both of which roll the pod.

    Those are the documents of `files`, each ConfigMap and Secret their pods name, and the
    ciphertext digest of each secret key those hold. So a rotation renames the Job, and no
    value enters the hash.

    Raises:
        KeyError: The role renders no file, ConfigMap or Secret of that name.
    """
    rendered = ctx["manifests_documents"]
    inputs = [doc for file in files for doc in rendered[file]]
    held = {
        (doc["kind"], doc["metadata"]["name"]): doc
        for docs in rendered.values()
        for doc in docs
    }
    for entry in ctx.get("render_secrets") or []:
        keys = {field: f"${{{key}}}" for field, key in entry["string_data"].items()}
        held["Secret", entry["name"]] = keys
    refs = {
        ref
        for doc in inputs
        if (template := pod_template(K8sObject.from_item(doc)))
        for ref in pod_references(template)
    }
    inputs += [held[ref] for ref in sorted(refs - CLUSTER_OWNED)]
    text = json.dumps(inputs, sort_keys=True)
    digests = secret_digests(ctx)
    return digest8([inputs, {k: v for k, v in digests.items() if f"${{{k}}}" in text}])


def key_ciphertext_digest(ctx: Context, key: str) -> str:
    """The digest of `key`'s ciphertext, or "" when no secret is named `key`.

    A Job that carries it in its spec is renamed by a rotation of `key`, and no value enters
    the spec.
    """
    return secret_digests(ctx).get(key, "")


def secret_digests(ctx: Context) -> dict[str, str]:
    """`secret_store.digests` of the repository holding the role being rendered."""
    return secret_store.digests(secrets_dir_of(Path(ctx["role_path"])))
