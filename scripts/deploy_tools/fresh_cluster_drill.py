#!/usr/bin/env python3
"""The fresh-cluster case of the Flux deletion drill (`flux-deletion-drill.yml`).

Break-glass promotion onto a rebuilt cluster that can reach neither GHCR nor a registry
(`docs/recovery/break-glass.md`, *A fresh or rebuilt cluster*). The workflow runs it on a second kind
cluster whose node cannot resolve any name: the Flux controllers and zot come from image
archives, and zot is the zot role's own render. This module writes what the workflow applies
and judges what the cluster reports, as `deletion_drill.py` does for the other cases.

The case also rehearses the order of a rebuild (`docs/deploy/flux-deploy-plane.md`,
*Bootstrapping Flux on a rebuilt cluster*): the OCIRepository alone, then the plumbing closure,
which cannot decrypt until `sops-age` exists, then a stand-in for the Longhorn restores, and
the root Kustomization last, which must adopt the restored claim.

- `build` writes `kind.yaml` (the cluster's CIDRs, so the Service's pinned ClusterIP is
  valid), `images.json` (each image the case loads), `prereq/`, `volumes/`, `zot/`,
  `components.yaml` (the flux role's render), `bundle/`, `hand/` and `push.json`. The
  bundle's cluster-vars file is encrypted to a throwaway age key with the `sops` on PATH.
- `archive` names a crane OCI layout for containerd and tars it, as the kit holds an image.
- `volumes` writes a hostPath PersistentVolume pre-bound to each claim zot mounts, and prints
  the command that creates each one's directory. The runbook and the drill both run it,
  because a rebuilt cluster has no Longhorn to serve the claims.
- `zot` writes the zot role's render without its Secret, which a placeholder render leaves
  holding a placeholder. The operator creates the Secret from the real value first.
- `check <case>` prints one `case=<name> verdict=<pass|fail>` line, then one problem per line.

Run (the workflow's form):
    uv run python scripts/deploy_tools/fresh_cluster_drill.py build --bg-pubkey bg.pub \
        --age-recipient AGE_PUBLIC_KEY --out DIR
    uv run python scripts/deploy_tools/fresh_cluster_drill.py volumes --out DIR
    uv run python scripts/deploy_tools/fresh_cluster_drill.py zot --out DIR
"""

import json
import re
import subprocess
import sys
import tarfile
from collections.abc import Callable
from pathlib import Path


import yaml
from lib import yaml_fast
from lib.cli_help import ArgumentParser
from lib.exit_codes import FAILED, OK
from lib.k8s_conditions import NO_CONDITION, ConditionStatus
from lib.k8s_objects import K8sObject
from lib.estate import shared_vars
from lib.json_types import JsonObject, as_list, as_object, as_object_list, text_or
from lib.repo_paths import K8S_ROLES
from renderer.deletion_drill import (
    FIXTURES,
    FLUX_DEFAULTS,
    FLUX_NAMESPACE,
    ROOT,
    TIMEOUT,
    _artifact_revision,
    _find,
    _render_flux,
    _write_all,
    production_root,
    tag_directory,
)
from renderer.renderer_lib.bundle import (
    CLUSTER_VARS,
    CLUSTER_VARS_SECRET,
    cluster_vars_files,
    flux_files,
)
from renderer.renderer_lib.context import secret_keys
from renderer.renderer_lib.cluster import render_tag
from renderer.renderer_lib.namespace import namespace_documents
from renderer.renderer_lib.ordering import Edges
from renderer.renderer_lib.placeholders import placeholder_vars

CASE = "fresh-cluster"
# The plumbing tag substitutes from `cluster-vars`. The stateful tag follows it, and holds the
# claim and the marker ConfigMap.
PLUMBING = "fresh-plumbing"
FRESH = "fresh-drill"
FRESH_MARKER = "fresh-marker"
CLAIM = "data"
RESTORED_LABEL = "drill.homelab/restored-by-standin"
OWNER_LABEL = "kustomize.toolkit.fluxcd.io/name"
FIXTURE_KEY = "drill_fixture_key"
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


def host_path_volume(name: str, claim: JsonObject, path: str) -> JsonObject:
    """The hostPath PersistentVolume `name` at `path`, pre-bound to `claim`.

    It copies the claim's class, size and access modes, so the claim binds although no
    StorageClass serves that class. `type: Directory` refuses to mount a missing directory.
    """
    meta = as_object(claim["metadata"], "claim metadata")
    spec = as_object(claim["spec"], "claim spec")
    return {
        "apiVersion": "v1",
        "kind": "PersistentVolume",
        "metadata": {"name": name},
        "spec": {
            "capacity": as_object(spec["resources"], "claim resources")["requests"],
            "accessModes": spec["accessModes"],
            "storageClassName": spec["storageClassName"],
            "persistentVolumeReclaimPolicy": "Retain",
            "claimRef": {"namespace": meta["namespace"], "name": meta["name"]},
            "hostPath": {"path": path, "type": "Directory"},
        },
    }


def zot_volumes(files: dict[str, str]) -> tuple[dict[str, str], list[dict]]:
    """A hostPath PersistentVolume pre-bound to each claim zot's pod mounts.

    A hostPath volume ignores the pod's `fsGroup`, so each directory must exist before the
    pod starts, owned by the pod's user and group.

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
        volumes[f"pv-{name}.yaml"] = yaml.safe_dump(
            host_path_volume(f"break-glass-{name}", claim, path), sort_keys=False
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


def sops_encrypt(env_text: str, recipient: str) -> str:
    """Encrypt a dotenv file to one age recipient with the `sops` on PATH."""
    done = subprocess.run(
        ["sops", "--encrypt", "--input-type", "dotenv", "--output-type", "dotenv",
         "--age", recipient, "/dev/stdin"],
        input=env_text, capture_output=True, text=True, check=True,
    )  # fmt: skip
    return done.stdout


def fresh_bundle(ciphertext: str) -> dict[str, str]:
    """`cluster-vars`, the plumbing tag and the stateful tag, from the renderer's writers."""
    shared = cluster_vars_files(ciphertext, TIMEOUT)
    files = flux_files(
        {PLUMBING: True, FRESH: False},
        TIMEOUT,
        {p: t for p, t in shared.items() if p.startswith("flux/")},
        edges={FRESH: Edges(kept=frozenset({PLUMBING}))},
    )
    files |= shared
    for tag in (PLUMBING, FRESH):
        held = tag_directory(tag, "")
        files |= {f"cluster/{tag}/{name}": text for name, text in held.items()}
    return files


def restore_standin() -> list[dict]:
    """What a Longhorn restore leaves before the root: a volume and the claim bound to it.

    The claim is the stateful tag's own, so the root's apply meets the object that exists.
    """
    claim = as_object(
        yaml_fast.safe_load((FIXTURES / FRESH / "pvc.yaml").read_text()), "pvc.yaml"
    )
    metadata = as_object(claim["metadata"], "claim metadata")
    metadata["labels"] = {RESTORED_LABEL: "true"}
    as_object(claim["spec"], "claim spec")["storageClassName"] = ""
    return [host_path_volume("restored-data", claim, f"{VOLUME_ROOT}/restored"), claim]


def build(out: Path, pubkey: str, encrypt: Callable[[str], str]) -> None:
    """Write every file the fresh-cluster case reads under `out`.

    Args:
        out: An absent directory.
        pubkey: The public half of the key the bundle is signed with.
        encrypt: Turns the cluster-vars dotenv into SOPS ciphertext.
    """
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
    components = render_tag("flux", _stubs()).files["components.yaml"]
    (out / "components.yaml").write_text(components)
    files = fresh_bundle(encrypt(f"{FIXTURE_KEY}=on\n"))
    _write_all(out / "bundle", files)
    closure = (files[f"flux/{name}.yaml"] for name in (CLUSTER_VARS, PLUMBING))
    _write_all(
        out / "hand",
        {
            "secret.yaml": dump(secret, sort_keys=False),
            "ocirepository.yaml": dump(source, sort_keys=False),
            "closure.yaml": "---\n".join(closure),
            "standin.yaml": yaml.safe_dump_all(restore_standin(), sort_keys=False),
            "root.yaml": dump(production_root(), sort_keys=False),
        },
    )


def _object(items: list[dict], kind: str, name: str, namespace: str) -> K8sObject:
    """The named object's typed view, with every field empty when `items` holds none."""
    return K8sObject.from_item(_find(items, kind, name, namespace) or {})


def _ready(obj: K8sObject) -> bool:
    return obj.condition("Ready") is ConditionStatus.TRUE


def _message(obj: K8sObject) -> str:
    return obj.conditions.get("Ready", NO_CONDITION).message


def no_decrypt_problems(items: list[dict]) -> list[str]:
    """Judge the plumbing closure without `sops-age`: `cluster-vars` fails on decryption."""
    cluster_vars = _object(items, "Kustomization", CLUSTER_VARS, FLUX_NAMESPACE)
    if _ready(cluster_vars):
        return [f"{CLUSTER_VARS} is Ready without the sops-age Secret"]
    message = _message(cluster_vars)
    if "decrypt" not in message.lower() and "sops-age" not in message:
        return [f"{CLUSTER_VARS} failed, but not on decryption: {message[:200]!r}"]
    return []


def before_root_problems(items: list[dict]) -> list[str]:
    """Judge the cluster after the stand-in and before the root exists.

    Only the stand-in has written the claim, so the stateful tag has no Kustomization and no
    ConfigMap, and the claim carries the stand-in's label and no ownership label.
    """
    problems = []
    if _find(items, "Kustomization", FRESH, FLUX_NAMESPACE):
        problems.append(f"Kustomization {FRESH} exists before the root was applied")
    if _find(items, "ConfigMap", FRESH_MARKER, FRESH):
        problems.append(f"ConfigMap {FRESH_MARKER} exists before the root was applied")
    labels = _object(items, "PersistentVolumeClaim", CLAIM, FRESH).labels
    if RESTORED_LABEL not in labels:
        problems.append(f"claim {CLAIM} lacks the stand-in's label")
    if OWNER_LABEL in labels:
        problems.append(
            f"claim {CLAIM} already carries {OWNER_LABEL}, so Flux created it"
        )
    return problems


def fresh_cluster_problems(
    items: list[dict], url: str, tag: str, standin_uid: str
) -> list[str]:
    """Judge the fresh cluster once the root has applied the key-signed bundle.

    The source must follow `url`, zot's address, and be verified. The bundle at `tag` must
    be served and applied, which its ConfigMap proves. The root must have adopted the
    closure applied by hand and the claim whose uid is `standin_uid`, neither recreated.
    """
    source = _object(items, "OCIRepository", ROOT, FLUX_NAMESPACE)
    revision = _artifact_revision(items)
    problems = []
    if source.spec.get("url") != url:
        problems.append(f"OCIRepository {ROOT} does not follow {url}")
    if not _ready(source):
        message = _message(source) or "no Ready condition"
        problems.append(f"OCIRepository {ROOT} is not Ready: {message[:200]}")
    if source.condition("SourceVerified") is not ConditionStatus.TRUE:
        problems.append(f"OCIRepository {ROOT} reports no SourceVerified=True")
    if not revision.startswith(f"{tag}@"):
        problems.append(f"the served revision {revision!r} is not the {tag} bundle's")
    ks = _object(items, "Kustomization", FRESH, FLUX_NAMESPACE)
    if ks.status.get("lastAppliedRevision") != revision:
        problems.append(f"Kustomization {FRESH} has not applied {revision}")
    plumbing = _object(items, "Kustomization", PLUMBING, FLUX_NAMESPACE)
    for name, obj in ((PLUMBING, plumbing), (FRESH, ks)):
        if not _ready(obj):
            problems.append(f"Kustomization {name} is not Ready")
    if plumbing.labels.get(OWNER_LABEL) != ROOT:
        problems.append(f"Kustomization {PLUMBING} was not adopted by the root")
    if _find(items, "ConfigMap", FRESH_MARKER, FRESH) is None:
        problems.append(
            f"ConfigMap {FRESH_MARKER} is missing, so the bundle was not applied"
        )
    claim = _object(items, "PersistentVolumeClaim", CLAIM, FRESH)
    if RESTORED_LABEL not in claim.labels:
        problems.append(f"claim {CLAIM} lost the stand-in's label")
    held = _find(items, "PersistentVolumeClaim", CLAIM, FRESH) or {}
    if held.get("metadata", {}).get("uid") != standin_uid:
        problems.append(f"claim {CLAIM} is not the stand-in's object (uid changed)")
    if claim.labels.get(OWNER_LABEL) != FRESH:
        problems.append(f"claim {CLAIM} is not owned by Kustomization {FRESH}")
    secret = _find(items, "Secret", CLUSTER_VARS_SECRET, FLUX_NAMESPACE)
    if FIXTURE_KEY not in (secret or {}).get("data", {}):
        problems.append(f"{CLUSTER_VARS_SECRET} holds no {FIXTURE_KEY}")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("build", help="write the files the fresh-cluster case applies")
    b.add_argument(
        "--bg-pubkey", type=Path, required=True, help="the throwaway public key"
    )
    b.add_argument(
        "--age-recipient", required=True, help="the throwaway age public key"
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
    c = sub.add_parser("check", help="judge `kubectl get ... -o json` read from stdin")
    c.add_argument("case", choices=["no-decrypt", "before-root", CASE])
    c.add_argument(
        "--standin-uid", default="", help=f"{CASE}: the stand-in claim's uid"
    )
    args = parser.parse_args(argv)
    if args.command == "build":
        args.out.mkdir(parents=True)
        build(
            args.out,
            args.bg_pubkey.read_text(),
            lambda text: sops_encrypt(text, args.age_recipient),
        )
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
    items = json.load(sys.stdin)["items"]
    if args.case == CASE:
        source, _ = break_glass_source("")
        url, tag = source["spec"]["url"], push_target(source)["tag"]
        problems = fresh_cluster_problems(items, url, tag, args.standin_uid)
    elif args.case == "no-decrypt":
        problems = no_decrypt_problems(items)
    else:
        problems = before_root_problems(items)
    print(f"case={args.case} verdict={'fail' if problems else 'pass'}")
    print("\n".join(problems))
    return FAILED if problems else OK


if __name__ == "__main__":
    sys.exit(main())
