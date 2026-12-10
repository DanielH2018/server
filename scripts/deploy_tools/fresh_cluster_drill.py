#!/usr/bin/env python3
"""The fresh-cluster case of the Flux deletion drill (`flux-deletion-drill.yml`).

Break-glass promotion onto a rebuilt cluster that can reach neither GHCR nor a registry
(`docs/recovery/break-glass.md`, *A fresh or rebuilt cluster*). The workflow runs it on a second kind
cluster whose node cannot resolve any name: the Flux controllers and zot come from image
archives, and zot is the zot role's own render. This module writes what the workflow applies
and judges what the cluster reports, as `deletion_drill.py` does for the other cases.

- `build` writes `kind.yaml` (the cluster's CIDRs, so the Service's pinned ClusterIP is
  valid), `images.json` (each image the case loads), `prereq/`, `volumes/`, `zot/`,
  `bundle/`, `hand/` and `push.json`.
- `archive` names a crane OCI layout for containerd and tars it, as the kit holds an image.
- `volumes` writes a hostPath PersistentVolume pre-bound to each claim zot mounts, and prints
  the command that creates each one's directory. The runbook and the drill both run it,
  because a rebuilt cluster has no Longhorn to serve the claims.
- `zot` writes the zot role's render without its Secret, which a placeholder render leaves
  holding a placeholder. The operator creates the Secret from the real value first.
- `check` prints one `case=fresh-cluster verdict=<pass|fail>` line, then one problem per line.

Run (the workflow's form):
    uv run python scripts/deploy_tools/fresh_cluster_drill.py build --bg-pubkey bg.pub --out DIR
    uv run python scripts/deploy_tools/fresh_cluster_drill.py volumes --out DIR
    uv run python scripts/deploy_tools/fresh_cluster_drill.py zot --out DIR
"""

import json
import re
import sys
import tarfile
from pathlib import Path


import yaml
from lib import yaml_fast
from lib.cli_help import ArgumentParser
from lib.exit_codes import FAILED, OK
from lib.k8s_conditions import ConditionStatus
from lib.estate import shared_vars
from lib.json_types import as_list, as_object, as_object_list, text_or
from lib.repo_paths import K8S_ROLES
from renderer.deletion_drill import (
    FLUX_DEFAULTS,
    FLUX_NAMESPACE,
    ROOT,
    _artifact_revision,
    _condition,
    _find,
    _render_flux,
    _write_all,
    bundle,
    production_root,
)
from renderer.renderer_lib.context import secret_keys
from renderer.renderer_lib.cluster import flux_job_image, render_tag
from renderer.renderer_lib.namespace import namespace_documents
from renderer.renderer_lib.placeholders import placeholder_vars

CASE = "fresh-cluster"
FRESH = "fresh-drill"
FRESH_MARKER = "fresh-marker"
COMPONENTS = K8S_ROLES / "flux" / "files" / "gotk-components.yaml"
ZOT_DEFAULTS = K8S_ROLES / "zot" / "defaults" / "main.yml"
ZOT_DEPLOYMENT = "zot"
KUSTOMIZATION = "kustomization.yaml"
ZOT_NAMESPACE = "homelab"
ZOT_WRITER_SECRET = "zot-writer"
# The zot pod's images: the registry, then the init container that hashes the writer's password.
ZOT_IMAGE_KEYS = ("zot_k8s_image", "zot_k8s_htpasswd_image")
VOLUME_ROOT = "/var/lib/homelab-break-glass"
# The annotation containerd's importer takes verbatim as the image's name.
CONTAINERD_NAME = "io.containerd.image.name"
IMAGE_LINE = re.compile(r"^\s+image: (\S+)$", re.MULTILINE)


# --- The images the kit holds ---------------------------------------------------------


def kit_images() -> list[str]:
    """The three controller images `gotk-components.yaml` pins, then the zot pod's two images."""
    controllers = IMAGE_LINE.findall(COMPONENTS.read_text())
    defaults = as_object(
        yaml_fast.safe_load(ZOT_DEFAULTS.read_text()), str(ZOT_DEFAULTS)
    )
    zot = []
    for key in ZOT_IMAGE_KEYS:
        ref = defaults[key]
        if not isinstance(ref, str):
            raise ValueError(f"{ZOT_DEFAULTS}: {key} is not a string")
        zot.append(ref)
    return [*controllers, *zot]


def containerd_name(ref: str) -> str:
    """The name the kubelet looks `ref` up by: the normalized repository at its digest.

    CRI drops the tag of a `repo:tag@digest` reference and adds `docker.io/library/` to a
    bare Docker Hub name, so an image stored under any other name is pulled again.

    Raises:
        ValueError: `ref` is not pinned by a sha256 digest.
    """
    name, _, digest = ref.partition("@")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise ValueError(f"{ref} is not pinned by digest")
    if ":" in name.rsplit("/", 1)[-1]:
        name = name.rsplit(":", 1)[0]
    first = name.split("/", 1)[0]
    if "/" not in name or not ("." in first or ":" in first or first == "localhost"):
        name = f"docker.io/{name if '/' in name else 'library/' + name}"
    return f"{name}@{digest}"


def name_layout(layout: Path, ref: str) -> None:
    """Name the one manifest of `layout`'s `index.json` for containerd, after checking its digest.

    A layout `crane pull --format=oci` writes for an index-pinned reference holds the whole
    index, so its one entry carries the pinned digest. Anything else would import under a
    digest no Deployment names.

    Raises:
        ValueError: The layout holds more or fewer than one manifest, or not the pinned one.
    """
    path = layout / "index.json"
    index = json.loads(path.read_text())
    digest = ref.partition("@")[2]
    served = [m["digest"] for m in index.get("manifests", [])]
    if served != [digest]:
        raise ValueError(f"{layout} holds {served}, not the pinned {digest}")
    entry = index["manifests"][0]
    entry["annotations"] = {
        **entry.get("annotations", {}),
        CONTAINERD_NAME: containerd_name(ref),
    }
    path.write_text(json.dumps(index))


def archive(layout: Path, ref: str, out: Path) -> None:
    """Name `layout` for `ref` and write it as the tar `ctr images import` reads."""
    name_layout(layout, ref)
    with tarfile.open(out, "w") as tar:
        for path in sorted(layout.rglob("*")):
            tar.add(path, arcname=str(path.relative_to(layout)), recursive=False)


# --- What the case applies ------------------------------------------------------------


def kind_config() -> dict:
    """A kind cluster on the k3s CIDRs, so zot's pinned ClusterIP is in range."""
    found = shared_vars()
    return {
        "kind": "Cluster",
        "apiVersion": "kind.x-k8s.io/v1alpha4",
        "networking": {
            "podSubnet": found["k3s_pod_cidr"],
            "serviceSubnet": found["k3s_service_cidr"],
        },
    }


def _stubs() -> dict:
    return placeholder_vars(secret_keys())


def zot_files(*, node_pin: bool = True) -> dict[str, str]:
    """The zot role's rendered directory without its Secrets, for `kubectl apply -k`.

    A placeholder render leaves each Secret value a placeholder, and an apply would overwrite
    the Secret the operator created from the real value. The drill passes `node_pin=False`,
    because the pin names a production host, which no kind node is.
    """
    rendered = render_tag("zot", _stubs()).files
    files, dropped = {}, set()
    for name, text in rendered.items():
        if name == KUSTOMIZATION:
            continue
        docs = [as_object(d, name) for d in yaml_fast.safe_load_all(text) if d]
        kept = [d for d in docs if d.get("kind") != "Secret"]
        if not kept:
            dropped.add(name)
            continue
        changed = len(kept) != len(docs)
        if not node_pin:
            for doc in kept:
                spec = as_object(doc.get("spec") or {}, f"{name} spec")
                template = as_object(spec.get("template") or {}, f"{name} template")
                pod = as_object(template.get("spec") or {}, f"{name} pod spec")
                changed |= pod.pop("nodeSelector", None) is not None
        files[name] = yaml.safe_dump_all(kept, sort_keys=False) if changed else text
    kustomization = as_object(
        yaml_fast.safe_load(rendered[KUSTOMIZATION]), KUSTOMIZATION
    )
    kustomization["resources"] = [
        r
        for r in as_list(kustomization["resources"], "kustomization resources")
        if r not in dropped
    ]
    files[KUSTOMIZATION] = yaml.safe_dump(kustomization, sort_keys=False)
    return files


def prereq_files() -> dict[str, str]:
    """The `homelab` Namespace and the PriorityClasses, from their own renders as on a rebuild."""
    files = {
        name: yaml.safe_dump(doc, sort_keys=False)
        for name, doc in namespace_documents().items()
    }
    files["priorityclass.yaml"] = render_tag("cluster-base", _stubs()).files[
        "priorityclass.yaml"
    ]
    return files


def zot_volumes(files: dict[str, str]) -> tuple[dict[str, str], list[dict]]:
    """A hostPath PersistentVolume pre-bound to each claim zot's pod mounts.

    The PV copies the claim's class, size and access modes, so the claim binds although no
    StorageClass serves that class. A hostPath volume ignores the pod's `fsGroup`, so the
    directory must exist first, owned by the pod's user and group; `type: Directory` refuses
    to mount one that does not.

    Returns:
        The PV manifests by file name, and one `{"path", "uid", "gid"}` entry per directory.

    Raises:
        ValueError: The render holds no `zot` Deployment, or it mounts no claim.
    """
    documents = [
        as_object(d, "zot render document")
        for text in files.values()
        for d in yaml_fast.safe_load_all(text)
        if d
    ]
    docs = [
        d for d in documents if d.get("kind") in ("Deployment", "PersistentVolumeClaim")
    ]
    deployment = next(
        (
            d
            for d in docs
            if (d["kind"], as_object(d["metadata"], "metadata")["name"])
            == ("Deployment", ZOT_DEPLOYMENT)
        ),
        None,
    )
    if deployment is None:
        raise ValueError(f"the zot render holds no Deployment {ZOT_DEPLOYMENT}")
    template = as_object(
        as_object(deployment["spec"], "Deployment spec")["template"], "pod template"
    )
    pod = as_object(template["spec"], "pod spec")
    mounted = {
        text_or(as_object(v["persistentVolumeClaim"], "volume claim")["claimName"])
        for v in as_object_list(pod.get("volumes"), "pod volumes")
        if "persistentVolumeClaim" in v
    }
    if not mounted:
        raise ValueError(f"Deployment {ZOT_DEPLOYMENT} mounts no claim")
    security = as_object(pod.get("securityContext") or {}, "securityContext")
    volumes, dirs = {}, []
    for claim in docs:
        meta = as_object(claim["metadata"], "claim metadata")
        name = text_or(meta["name"])
        if claim["kind"] != "PersistentVolumeClaim" or name not in mounted:
            continue
        path = f"{VOLUME_ROOT}/{name}"
        spec = as_object(claim["spec"], "claim spec")
        volumes[f"pv-{name}.yaml"] = yaml.safe_dump(
            {
                "apiVersion": "v1",
                "kind": "PersistentVolume",
                "metadata": {"name": f"break-glass-{name}"},
                "spec": {
                    "capacity": as_object(spec["resources"], "claim resources")[
                        "requests"
                    ],
                    "accessModes": spec["accessModes"],
                    "storageClassName": spec["storageClassName"],
                    "persistentVolumeReclaimPolicy": "Retain",
                    "claimRef": {
                        "namespace": meta["namespace"],
                        "name": name,
                    },
                    "hostPath": {"path": path, "type": "Directory"},
                },
            },
            sort_keys=False,
        )
        dirs.append(
            {
                "path": path,
                "uid": security.get("runAsUser", 0),
                "gid": security.get("fsGroup", security.get("runAsGroup", 0)),
            }
        )
    return volumes, dirs


def mkdir_command(entry: dict) -> str:
    """The command that creates one PV's directory on the node, owned for the pod."""
    return f"install -d -o {entry['uid']} -g {entry['gid']} {entry['path']}"


def write_volumes(out: Path) -> list[dict]:
    """Write zot's PVs and `dirs.txt` under `out`, and return the directories.

    `dirs.txt` holds one `<uid> <gid> <path>` line per PV. It is not a manifest, so
    `kubectl apply -f <out>` skips it.
    """
    volumes, dirs = zot_volumes(zot_files())
    out.mkdir(parents=True, exist_ok=True)
    _write_all(out, volumes)
    lines = "".join(f"{d['uid']} {d['gid']} {d['path']}\n" for d in dirs)
    (out / "dirs.txt").write_text(lines)
    return dirs


def break_glass_source(pubkey: str) -> tuple[dict, dict]:
    """The flux role's break-glass OCIRepository and Secret, at the role's own address."""
    sync, secrets = _render_flux(
        {"flux_break_glass": "true", "flux_break_glass_public_key": pubkey}
    )
    source = next(
        d for d in sync if (d["kind"], d["metadata"]["name"]) == ("OCIRepository", ROOT)
    )
    source["spec"]["interval"] = "15s"
    name = as_object(
        yaml_fast.safe_load(FLUX_DEFAULTS.read_text()), str(FLUX_DEFAULTS)
    )["flux_break_glass_secret"]
    secret = next(d for d in secrets if d["metadata"]["name"] == name)
    return source, secret


def push_target(source: dict) -> dict[str, str]:
    """The repository path and tag `source` follows, which the runner pushes to."""
    return {
        "repository": source["spec"]["url"].split("/", 3)[3],
        "tag": source["spec"]["ref"]["tag"],
    }


def build(out: Path, pubkey: str) -> None:
    """Write every file the fresh-cluster case reads under `out`."""
    source, secret = break_glass_source(pubkey)
    dump = yaml.safe_dump
    images = [
        {"ref": ref, "name": containerd_name(ref), "archive": f"image-{i}.tar"}
        for i, ref in enumerate(kit_images())
    ]
    (out / "kind.yaml").write_text(dump(kind_config(), sort_keys=False))
    (out / "images.json").write_text(json.dumps(images, indent=1) + "\n")
    (out / "push.json").write_text(json.dumps(push_target(source)) + "\n")
    _write_all(out / "prereq", prereq_files())
    write_volumes(out / "volumes")
    _write_all(out / "zot", zot_files(node_pin=False))
    _write_all(out / "bundle", bundle((FRESH,), flux_job_image(), keep_pvcs=False))
    _write_all(
        out / "hand",
        {
            "secret.yaml": dump(secret, sort_keys=False),
            "ocirepository.yaml": dump(source, sort_keys=False),
            "root.yaml": dump(production_root(), sort_keys=False),
        },
    )


# --- Judging the cluster --------------------------------------------------------------


def fresh_cluster_problems(items: list[dict], url: str, tag: str) -> list[str]:
    """Judge the key-signed bundle on the fresh cluster.

    The source must follow `url`, zot's address, and be verified. The
    bundle at `tag` must be served and applied, which its ConfigMap proves.
    """
    source = _find(items, "OCIRepository", ROOT, FLUX_NAMESPACE)
    revision = _artifact_revision(items)
    problems = []
    if (source or {}).get("spec", {}).get("url") != url:
        problems.append(f"OCIRepository {ROOT} does not follow {url}")
    ready = _condition(source, "Ready")
    if ready.status is not ConditionStatus.TRUE:
        message = ready.message or "no Ready condition"
        problems.append(f"OCIRepository {ROOT} is not Ready: {message[:200]}")
    if _condition(source, "SourceVerified").status is not ConditionStatus.TRUE:
        problems.append(f"OCIRepository {ROOT} reports no SourceVerified=True")
    if not revision.startswith(f"{tag}@"):
        problems.append(f"the served revision {revision!r} is not the {tag} bundle's")
    ks = _find(items, "Kustomization", FRESH, FLUX_NAMESPACE)
    if (ks or {}).get("status", {}).get("lastAppliedRevision") != revision:
        problems.append(f"Kustomization {FRESH} has not applied {revision}")
    if _find(items, "ConfigMap", FRESH_MARKER, FRESH) is None:
        problems.append(
            f"ConfigMap {FRESH_MARKER} is missing, so the bundle was not applied"
        )
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("build", help="write the files the fresh-cluster case applies")
    b.add_argument(
        "--bg-pubkey", type=Path, required=True, help="the throwaway public key"
    )
    b.add_argument("--out", type=Path, required=True, help="an absent directory")
    a = sub.add_parser(
        "archive", help="name a crane OCI layout for containerd and tar it"
    )
    a.add_argument("--layout", type=Path, required=True, help="the layout directory")
    a.add_argument("--ref", required=True, help="the digest-pinned reference it holds")
    a.add_argument("--out", type=Path, required=True, help="the tar to write")
    v = sub.add_parser("volumes", help="write the PVs zot's claim binds on a rebuild")
    v.add_argument("--out", type=Path, required=True, help="an absent directory")
    z = sub.add_parser(
        "zot", help="write zot's render without its Secret, for `kubectl apply -k`"
    )
    z.add_argument("--out", type=Path, required=True, help="an absent directory")
    sub.add_parser("check", help="judge `kubectl get ... -o json` read from stdin")
    args = parser.parse_args(argv)
    if args.command == "build":
        args.out.mkdir(parents=True)
        build(args.out, args.bg_pubkey.read_text())
        print(f"built {args.out}")
        return OK
    if args.command == "volumes":
        args.out.mkdir(parents=True)
        dirs = write_volumes(args.out)
        print(
            f"wrote {len(dirs)} PersistentVolume(s) to {args.out}; on zot's node run:"
        )
        for entry in dirs:
            print(f"sudo {mkdir_command(entry)}")
        return OK
    if args.command == "zot":
        args.out.mkdir(parents=True)
        _write_all(args.out, zot_files())
        print(
            f"wrote zot's render to {args.out} without its Secret; create Secret "
            f"{ZOT_WRITER_SECRET} in {ZOT_NAMESPACE} before `kubectl apply -k {args.out}`"
        )
        return OK
    if args.command == "archive":
        try:
            archive(args.layout, args.ref, args.out)
        except ValueError as err:
            print(f"archive: {err}", file=sys.stderr)
            return FAILED
        print(f"archived {args.ref} as {containerd_name(args.ref)}")
        return OK
    source, _ = break_glass_source("")
    target = push_target(source)
    items = json.load(sys.stdin)["items"]
    problems = fresh_cluster_problems(items, source["spec"]["url"], target["tag"])
    print(f"case={CASE} verdict={'fail' if problems else 'pass'}")
    print("\n".join(problems))
    return FAILED if problems else OK


if __name__ == "__main__":
    sys.exit(main())
