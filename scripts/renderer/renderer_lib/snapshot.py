"""The `<tag>-snapshot` directory: one Job that snapshots a role's claims before `<tag>` applies.

For each published tag whose role declares `k8s_autodeploy_snapshot_pvcs` (`role_defaults`),
the render writes `DIR/cluster/<tag>-snapshot/` (`docs/deploy/flux-deploy-plane.md`, *The snapshot
Job*). It holds:

- the Job `snapshot-<tag>-<spec digest8>` in `flux-system`, which runs
  `scripts/renderer/job_files/flux_snapshot.py`. Its spec carries the role's `digest8`,
  the first eight hex characters of `digests.json`'s `own` for `<tag>`, and the claims, each
  with its app image (`_app_image`), so a change to the role's content renames the Job and Flux
  runs it again;
- the ConfigMap `snapshot-<tag>-<content digest8>` with the script and a byte copy of each
  module it imports. The Job's spec names it, so a script fix renames the Job too, and that run
  keeps a claim's newest snapshot when it is ready and carries the same `digest8`;
- the ServiceAccount `snapshot-<tag>` and its RBAC: create, list and delete Snapshots and
  read Volumes in `longhorn-system`, read the `<tag>` Kustomization, and, in a ClusterRole,
  read the claims' PVCs by name and every PV, whose names Longhorn generates.

`ordering.py` gives `<tag>-snapshot` the edges of `<tag>` and makes `<tag>` depend on it. The
Job census in `scripts/renderer/tests/_job_census.py` reads the directory like any other.

Each claim's namespace is the namespace of the PersistentVolumeClaim `<tag>` renders under that
name. A snapshot claim the tag renders no PVC for fails the render, as does a snapshot name
that could pass Longhorn's 63-byte delete limit.
"""

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from lib.tag_kinds import SNAPSHOT
from pathlib import Path

from renderer.renderer_lib.manifest_yaml import dump, dump_all

from lib import yaml_fast
from lib.estate import group_var
from lib.import_closure import closure
from lib.json_types import as_object
from lib.k8s_roles import role_defaults
from lib.repo_paths import JOB_FILES, K8S_ROLES
from renderer.renderer_lib.bundle import (
    CLUSTER_DIR,
    FLUX_NAMESPACE,
    KUSTOMIZATION,
    digest,
    kustomization_text,
)
from renderer.renderer_lib.cluster import RenderedTag
from renderer.renderer_lib.digest8 import configmap_digest8, job_spec_digest8
from renderer.renderer_lib.documents import parse_documents
from renderer.renderer_lib.environment import RenderError
from renderer.renderer_lib.images import BuiltImage, app_image
from renderer.renderer_lib.prepull import pod_specs

SCRIPT = JOB_FILES / "flux_snapshot.py"
SNAPSHOT_DEFAULTS = K8S_ROLES / "volume-snapshot" / "defaults" / "main.yml"
MOUNT = "/opt/snapshot"
# Longhorn's delete webhook refuses a longer snapshot name through every route.
NAME_LIMIT = 63
# On a workload's own metadata: a version that decides what the app's data looks like and that no
# image names, such as a plugin its start script pins. `promote` resets no failed revision that
# changes it.
DATA_VERSION = "homelab/data-version"
# `%Y%m%d%H%M%S`, the token the Job appends at run time.
TOKEN_WIDTH = 14
# Below the Kustomization's `timeout`, so the Job fails with its own message before Flux reports a
# bare timeout.
DEADLINE_MARGIN_S = 60
SA_CA = "/var/run/secrets/kubernetes.io/serviceaccount/ca.crt"
_DURATION = re.compile(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?")


def seconds(duration: str) -> int:
    """A Go duration of whole hours, minutes and seconds, such as `600s`, in seconds.

    Raises:
        RenderError: Any other form.
    """
    match = _DURATION.fullmatch(duration)
    if not duration or match is None:
        raise RenderError(f"{duration!r} is not a duration of h, m and s")
    hours, minutes, secs = (int(part or 0) for part in match.groups())
    return hours * 3600 + minutes * 60 + secs


def snapshot_name(
    tag: str, digest8: str, claim: str, token: str = "0" * TOKEN_WIDTH
) -> str:
    """The Job's snapshot name for `claim`, with a token of the run-time width by default.

    `<claim>` drops a leading `<tag>-`, by the rule `claim.yml` and `volume-revert` use.
    `flux_snapshot.snapshot_name` builds the same name at run time.
    """
    short = claim.removeprefix(f"{tag}-") or claim
    return f"autodeploy-{tag}-{digest8}-{short}-{token}"


def role_digest8(tag: RenderedTag) -> str:
    """The first eight hex characters of `own`, the digest `digests.json` records for `tag`.

    `own` covers `cluster/<tag>/` alone, so this is computed from the directory as written.
    """
    return digest(
        {f"{CLUSTER_DIR}/{tag.tag}/{f}": t.encode() for f, t in tag.files.items()}
    )[:8]


@dataclass(frozen=True)
class SnapshotClaim:
    """What the Job needs to know of one claim beside its name.

    Attributes:
        namespace: The PVC's namespace.
        image: Its app image (`_app_image`).
    """

    namespace: str
    image: str


def _writes(pod: Mapping, container: Mapping, claim: str) -> bool:
    """Whether `container` of the pod spec `pod` mounts the PVC `claim` read-write."""
    volumes = {
        v["name"]
        for v in pod.get("volumes") or []
        if (v.get("persistentVolumeClaim") or {}).get("claimName") == claim
    }
    return any(
        m["name"] in volumes and not m.get("readOnly")
        for m in container.get("volumeMounts") or []
    )


def _app_image(
    tag: str,
    files: Mapping[str, str],
    claim: str,
    migrator: str | None,
    images: Mapping[str, BuiltImage],
) -> str:
    """The app image of `claim`: the one whose update can migrate the data on the volume.

    That is what the container that writes the volume runs. Only the regular containers of
    `tag`'s Deployments and StatefulSets count: an init container or a Job that writes the
    volume is a helper, and its image is no app's. When the app migrates the data through a
    database server, the server writes the volume, so the role names the container that runs
    the migration, an init container or a regular one, as `migrator`.

    Raises:
        RenderError: Those containers run no image or more than one, so none is the app's.
    """
    pods = [pod for _, pod in pod_specs(files)]
    if migrator is None:
        source = "written by containers"
        containers = [
            container
            for pod in pods
            for container in pod.get("containers") or []
            if _writes(pod, container, claim)
        ]
    else:
        source = f"migrated by containers named {migrator}"
        containers = [
            container
            for pod in pods
            for key in ("initContainers", "containers")
            for container in pod.get(key) or []
            if container["name"] == migrator
        ]
    found = {app_image(str(container["image"]), images) for container in containers}
    if len(found) != 1:
        raise RenderError(
            f"{tag}'s snapshot claim {claim} is {source} of {len(found)} app images "
            f"{sorted(found)}, and the snapshot Job records exactly one"
        )
    return found.pop()


def snapshot_claims(
    tag: str,
    files: Mapping[str, str],
    claims: Iterable[str],
    migrators: Mapping[str, str],
    images: Mapping[str, BuiltImage],
) -> dict[str, SnapshotClaim]:
    """Each of `claims` mapped to what `tag`'s render says of it.

    Args:
        tag: The deploy tag.
        files: The tag's rendered files, by name.
        claims: The role's `snapshot_pvcs`.
        migrators: The role's `snapshot_migrators`.
        images: The images the tag's role builds.

    Raises:
        RenderError: A claim matches no rendered PersistentVolumeClaim, or has no one app
            image.
    """
    rendered = {
        obj.name: obj.namespace
        for obj, _ in parse_documents(files.values())
        if obj.kind == "PersistentVolumeClaim"
    }
    missing = sorted(set(claims) - set(rendered))
    if missing:
        raise RenderError(
            f"{tag} declares the snapshot claims {missing} in k8s_autodeploy_snapshot_pvcs, "
            "and its render holds no PersistentVolumeClaim of that name"
        )
    return {
        claim: SnapshotClaim(
            rendered[claim],
            _app_image(tag, files, claim, migrators.get(claim), images),
        )
        for claim in claims
    }


def _binding(kind: str, name: str, namespace: str | None) -> dict:
    meta = {"name": name} | ({"namespace": namespace} if namespace else {})
    return {
        "apiVersion": "rbac.authorization.k8s.io/v1",
        "kind": f"{kind}Binding",
        "metadata": meta,
        "roleRef": {
            "apiGroup": "rbac.authorization.k8s.io",
            "kind": kind,
            "name": name,
        },
        "subjects": [
            {"kind": "ServiceAccount", "name": name, "namespace": FLUX_NAMESPACE}
        ],
    }


def rbac(tag: str, claims: Iterable[str]) -> list[dict]:
    """The ServiceAccount `snapshot-<tag>` and the grants `flux_snapshot.py` uses, no more.

    The Roles sit only in `longhorn-system` and `flux-system`, which exist before any tag
    applies. The PVC read goes in the ClusterRole, narrowed to the claim names, because a
    Role in a namespace `<tag>` creates would fail the snapshot's apply on the tag's first
    revision, which `<tag>` waits on.
    """
    name = f"snapshot-{tag}"
    rules: dict[str, list[dict]] = {
        "longhorn-system": [
            {
                "apiGroups": ["longhorn.io"],
                "resources": ["snapshots"],
                "verbs": ["get", "list", "create", "delete"],
            },
            {"apiGroups": ["longhorn.io"], "resources": ["volumes"], "verbs": ["get"]},
        ],
        FLUX_NAMESPACE: [
            {
                "apiGroups": ["kustomize.toolkit.fluxcd.io"],
                "resources": ["kustomizations"],
                "resourceNames": [tag],
                "verbs": ["get"],
            }
        ],
    }
    docs: list[dict] = [
        {
            "apiVersion": "v1",
            "kind": "ServiceAccount",
            "metadata": {"name": name, "namespace": FLUX_NAMESPACE},
        }
    ]
    for namespace, held in sorted(rules.items()):
        docs.append(
            {
                "apiVersion": "rbac.authorization.k8s.io/v1",
                "kind": "Role",
                "metadata": {"name": name, "namespace": namespace},
                "rules": held,
            }
        )
        docs.append(_binding("Role", name, namespace))
    docs.append(
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "ClusterRole",
            "metadata": {"name": name},
            "rules": [
                {
                    "apiGroups": [""],
                    "resources": ["persistentvolumeclaims"],
                    "resourceNames": sorted(claims),
                    "verbs": ["get"],
                },
                # Longhorn generates a PV's name, so this grant cannot be narrowed.
                {
                    "apiGroups": [""],
                    "resources": ["persistentvolumes"],
                    "verbs": ["get"],
                },
            ],
        }
    )
    docs.append(_binding("ClusterRole", name, None))
    return docs


def snapshot_files(
    tag: str,
    digest8: str,
    claims: Mapping[str, SnapshotClaim],
    image: str,
    retain: int,
    timeout: int,
    poll: int,
    deadline: int,
    scripts: Mapping[str, str],
) -> dict[str, str]:
    """The files of `cluster/<tag>-snapshot/`, by name, `kustomization.yaml` included.

    Args:
        tag: The deploy tag.
        digest8: The role's `digest8` (`role_digest8`).
        claims: Each snapshot claim, as `snapshot_claims` reads it.
        image: `k8s_python_image`.
        retain: `volume_snapshot_retain`; the script clamps it to a floor of 3.
        timeout: `volume_snapshot_timeout`, the seconds a snapshot has to become ready.
        poll: `volume_snapshot_poll_interval`, in seconds.
        deadline: The Job's `activeDeadlineSeconds`, below its Kustomization's `timeout`.
        scripts: The text of `flux_snapshot.py` and of each module it imports, by file name.

    Raises:
        RenderError: The longest snapshot name would pass `NAME_LIMIT` bytes.
    """
    longest = max((snapshot_name(tag, digest8, c) for c in claims), key=len)
    if len(longest.encode()) > NAME_LIMIT:
        raise RenderError(
            f"{tag}'s snapshot name {longest} is {len(longest.encode())} bytes, over "
            f"Longhorn's {NAME_LIMIT}-byte delete limit; shorten the tag or the claim name"
        )
    base = f"snapshot-{tag}"
    configmap: dict = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "", "namespace": FLUX_NAMESPACE},
        "data": dict(scripts),
    }
    configmap["metadata"]["name"] = f"{base}-{configmap_digest8(configmap)}"
    env = {
        "SNAPSHOT_TAG": tag,
        "SNAPSHOT_DIGEST8": digest8,
        "SNAPSHOT_CLAIMS": json.dumps(
            [
                {"name": name, "namespace": claim.namespace, "image": claim.image}
                for name, claim in sorted(claims.items())
            ],
            separators=(",", ":"),
        ),
        "SNAPSHOT_RETAIN": str(retain),
        "SNAPSHOT_TIMEOUT": str(timeout),
        "SNAPSHOT_POLL": str(poll),
        "SSL_CERT_FILE": SA_CA,
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    job: dict = {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {
            "name": "",
            "namespace": FLUX_NAMESPACE,
            "annotations": {"homelab/job-kind": "snapshot"},
        },
        "spec": {
            # One retry, which takes a fresh token, so it never collides with the first try.
            "backoffLimit": 1,
            "activeDeadlineSeconds": deadline,
            "template": {
                "metadata": {"labels": {"app": base}},
                "spec": {
                    "serviceAccountName": base,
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
                            "name": "snapshot",
                            "image": image,
                            "command": ["python3", f"{MOUNT}/{SCRIPT.name}"],
                            "env": [{"name": k, "value": v} for k, v in env.items()],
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
                                {"name": "script", "mountPath": MOUNT, "readOnly": True}
                            ],
                        }
                    ],
                    "volumes": [
                        {
                            "name": "script",
                            "configMap": {"name": configmap["metadata"]["name"]},
                        }
                    ],
                },
            },
        },
    }
    job["metadata"]["name"] = f"{base}-{job_spec_digest8(job)}"
    files = {
        "configmap.yaml": dump(configmap),
        "job.yaml": dump(job),
        "rbac.yaml": dump_all(rbac(tag, claims)),
    }
    files[KUSTOMIZATION] = kustomization_text(files)
    return files


def _defaults(path: Path) -> dict:
    return as_object(yaml_fast.safe_load(path.read_text()) or {}, str(path))


def attach_snapshots(
    rendered: list[RenderedTag],
    published: Iterable[str],
    timeout: str,
    images: Mapping[str, BuiltImage],
    roles: Path = K8S_ROLES,
) -> list[RenderedTag]:
    """`rendered` with `<tag>-snapshot` added for each published tag that declares claims.

    Runs after every pass that edits `cluster/<tag>/`, because the Job embeds that directory's
    digest, which must equal the `own` digest `digests.json` records.

    Args:
        rendered: The rendered tags, as they will be written.
        published: The tags the bundle publishes. No other tag gets a Kustomization, so no
            other tag gets a snapshot directory.
        timeout: The `timeout` of the `<tag>-snapshot` Kustomization, which takes the bundle's
            default (`bundle.flux_files`).
        images: The images the published tags' roles build.
        roles: The role tree whose defaults declare the claims.

    Raises:
        RenderError: A tag's claims cannot be read, match no rendered PVC, have no one app
            image, or make a snapshot name too long, or the deadline margin leaves no time.
    """
    published = set(published)
    defaults, problems = role_defaults(published & {t.tag for t in rendered}, roles)
    if problems:
        raise RenderError("; ".join(problems))
    if not any(own.snapshot_pvcs for own in defaults.values()):
        return rendered
    deadline = seconds(timeout) - DEADLINE_MARGIN_S
    if deadline <= 0:
        raise RenderError(
            f"a Kustomization timeout of {timeout} leaves the snapshot Job no time"
        )
    volume = _defaults(SNAPSHOT_DEFAULTS)
    image = group_var("k8s_python_image")
    scripts = {name: file.read_text() for name, file in closure(SCRIPT).items()}
    attached = []
    for tag in rendered:
        own = defaults.get(tag.tag)
        if own is None or not own.snapshot_pvcs:
            attached.append(tag)
            continue
        files = snapshot_files(
            tag.tag,
            role_digest8(tag),
            snapshot_claims(
                tag.tag, tag.files, own.snapshot_pvcs, own.snapshot_migrators, images
            ),
            image,
            int(volume["volume_snapshot_retain"]),
            int(volume["volume_snapshot_timeout"]),
            int(volume["volume_snapshot_poll_interval"]),
            deadline,
            scripts,
        )
        attached.append(tag.with_kind(SNAPSHOT, files))
    return attached
