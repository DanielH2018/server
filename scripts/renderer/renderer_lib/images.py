"""The image contexts a cluster render writes under `DIR/images/` (C1 *Cluster output*).

Each image a role's `image_builder_builds` lists gets `DIR/images/<name>/`, one file per file
of its context, written byte for byte. `DIR/images/tags.json` maps each name to its content tag,
`sha-<12 hex>` over those files as `derived.content_tag` computes it. A consumer reads only the
images its own role builds and those of the roles its `image_builder_uses` names (`role_tags`),
and its ref and `tags.json` come from one computation, which `ref_mismatches` holds. A `--role`
render writes the contexts those roles read alone, and `--all-images` writes every one.

No Kustomization applies these files (`paths_into_images`). promote's `images` job builds and
pushes them to GHCR, and a render given the digests that job settled pins each ref by its digest,
writes the map to `DIR/images/digests.json`, and refuses a ref that carries none.
`pull_policy_offences` refuses a GHCR content-tag ref whose policy is `Always` or unset.
"""

import json
import posixpath
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from pathlib import Path

import jinja2
import yaml

from lib import image_digests, yaml_fast
from lib.json_types import as_object
from lib.repo_paths import K8S_ROLES
from renderer.renderer_lib.bundle import CLUSTER_DIR, FLUX_DIR, KUSTOMIZATION
from renderer.renderer_lib.cluster import RenderedTag, RenderRefused, tag_context
from renderer.renderer_lib.environment import RenderError
from lib.k8s_roles import role_dirs
from renderer.renderer_lib.task_inputs import (
    image_builder_sites,
    image_contexts,
    used_builders,
)

IMAGES_DIR = "images"
TAGS_FILE = f"{IMAGES_DIR}/tags.json"
# A GHCR content tag is immutable, so a cached copy is always right; `Always` would fail every
# restart during a GHCR or WAN outage.
GHCR_PULL_POLICY = "IfNotPresent"
# A host render imports this module and `ci_images` is no HOST_INPUTS member, so the prefix is
# repeated and a test holds the two equal.
GHCR = "ghcr.io/danielh2018"
GHCR_REF = re.compile(
    re.escape(GHCR) + r"/[^:\s]+:sha-[0-9a-f]{12}(?:@sha256:[0-9a-f]{64})?"
)
_FROM = re.compile(
    r"^FROM\s+(?:--\S+\s+)*(\S+)(?:\s+AS\s+(\S+))?\s*$", re.MULTILINE | re.IGNORECASE
)


@dataclass(frozen=True)
class BuiltImage:
    """One image a role builds, as a render computed it.

    Attributes:
        role: The role whose tasks include `k8s/image-builder` for it.
        data: The context's files, each name mapped to its text.
        tag: The content tag over `data`.
        digest: The registry digest the tag's refs are pinned at, or "" for none.
    """

    role: str
    data: dict[str, str]
    tag: str
    digest: str = ""


def builder_roles(roles: Path = K8S_ROLES) -> list[str]:
    """The sorted roles that build an image."""
    return sorted(role.name for role in role_dirs(roles) if image_builder_sites(role))


def render_images(
    overrides: dict, tags: Iterable[str] | None = None
) -> dict[str, BuiltImage]:
    """Each built image's context and tag, rendered with `overrides` over its role's context.

    Args:
        overrides: The extra vars that outrank every other layer.
        tags: The deploy tags whose roles' images to build, those they use included, or None
            for every builder role.

    Raises:
        RenderError: A context fails to render, or two builds name the same image.
    """
    wanted = (
        None
        if tags is None
        else {role for tag in tags for role in (tag, *used_builders(K8S_ROLES / tag))}
    )
    images: dict[str, BuiltImage] = {}
    for role in builder_roles():
        if wanted is not None and role not in wanted:
            continue
        try:
            ctx = tag_context(K8S_ROLES / role, role, overrides)
            built = image_contexts(K8S_ROLES / role, ctx)
        except (ValueError, jinja2.TemplateError) as exc:
            raise RenderError(f"{role}'s image context: {exc}") from exc
        for name, context in built.items():
            if name in images:
                raise RenderError(
                    f"{role} and {images[name].role} both build the image {name}"
                )
            images[name] = BuiltImage(role, context.data, context.tag)
    return images


def pin(
    images: Mapping[str, BuiltImage], digests: Mapping[str, str]
) -> dict[str, BuiltImage]:
    """`images`, each with its digest from `digests`; ValueError when one has none."""
    found = image_digests.pin({n: i.tag for n, i in images.items()}, digests)
    return {n: replace(image, digest=found[n]) for n, image in images.items()}


def role_tags(
    images: Mapping[str, BuiltImage], role: str, roles: Path = K8S_ROLES
) -> dict[str, str]:
    """`k8s_built_image_tags` for `role`: each image it builds or uses, to `<tag>[@<digest>]`."""
    builders = {role, *used_builders(roles / role)}
    return {
        name: f"{image.tag}@{image.digest}" if image.digest else image.tag
        for name, image in images.items()
        if image.role in builders
    }


def app_image(ref: str, images: Mapping[str, BuiltImage]) -> str:
    """The ref that moves when the app in the container image `ref` changes.

    That is `ref` itself, digest included, for an image this repo does not build. A built image's
    content tag also moves for a comment in its Dockerfile, so its app is what its last stage
    is `FROM`.

    Raises:
        RenderError: `ref` is a built image that `images` lacks, or whose Dockerfile has no
            literal `FROM`.
    """
    if not GHCR_REF.fullmatch(ref):
        return ref
    name = ref.removeprefix(f"{GHCR}/").partition(":")[0]
    if name not in images:
        raise RenderError(f"{ref} is a built image, and this render builds no {name}")
    base = ""
    stages: dict[str, str] = {}
    for stage in _FROM.finditer(images[name].data.get("Dockerfile", "")):
        source, alias = stage.group(1), stage.group(2)
        base = stages.get(source, source)
        if alias:
            stages[alias] = base
    if not base or "$" in base:
        raise RenderError(f"{name}'s Dockerfile names no literal base image")
    return base


def image_files(images: Mapping[str, BuiltImage]) -> dict[str, str]:
    """The files under `DIR/images/`: contexts, `tags.json`, and `digests.json` when pinned."""
    files = {
        f"{IMAGES_DIR}/{name}/{key}": text
        for name, image in images.items()
        for key, text in image.data.items()
    }
    tags = {name: image.tag for name, image in images.items()}
    files[TAGS_FILE] = json.dumps(tags, indent=2, sort_keys=True) + "\n"
    digests = {f"{n}:{i.tag}": i.digest for n, i in images.items() if i.digest}
    if digests:
        files[image_digests.BUNDLE_FILE] = image_digests.dump(digests)
    return files


def ref_mismatches(
    directories: Mapping[str, Mapping[str, str]], tags: Mapping[str, str]
) -> list[str]:
    """Each image ref in `directories` that names a built image with a tag other than `tags`'.

    A ref is `/<name>:sha-<12 hex>`, which is how every consumer pin spells it. A ref to the
    mutable `latest` is not a content tag and is not compared.

    Args:
        directories: Each directory name under `cluster/` mapped to its files.
        tags: `tags.json`'s map.
    """
    if not tags:
        return []
    names = "|".join(re.escape(n) for n in sorted(tags, key=len, reverse=True))
    ref = re.compile(rf"/({names}):(sha-[0-9a-f]{{12}})\b")
    return [
        f"cluster/{directory}/{file} names {m.group(1)}:{m.group(2)}, and "
        f"{TAGS_FILE} names {tags[m.group(1)]}"
        for directory, files in sorted(directories.items())
        for file, text in sorted(files.items())
        for m in ref.finditer(text)
        if m.group(2) != tags[m.group(1)]
    ]


def _containers(node: yaml.Node | None) -> Iterator[tuple[yaml.MappingNode, dict]]:
    """Each mapping under `node` with an `image` key, and its keys to their key and value nodes."""
    if isinstance(node, yaml.SequenceNode):
        for item in node.value:
            yield from _containers(item)
    elif isinstance(node, yaml.MappingNode):
        keys = {
            k.value: (k, v) for k, v in node.value if isinstance(k, yaml.ScalarNode)
        }
        if "image" in keys:
            yield node, keys
        for _, value in node.value:
            yield from _containers(value)


def pull_policy_offences(directories: Mapping[str, Mapping[str, str]]) -> list[str]:
    """Each GHCR content-tag ref in `directories` whose `imagePullPolicy` is `Always` or unset.

    Args:
        directories: Each directory name under `cluster/` mapped to its files.
    """
    found = []
    for directory, files in sorted(directories.items()):
        for file, text in sorted(files.items()):
            if not GHCR_REF.search(text):
                continue
            for doc in yaml.compose_all(text, Loader=yaml_fast.Loader):
                for _, keys in _containers(doc):
                    image = str(keys["image"][1].value)
                    policy = keys.get("imagePullPolicy")
                    value = str(policy[1].value) if policy else "unset"
                    if GHCR_REF.fullmatch(image) and value in ("unset", "Always"):
                        found.append(
                            f"cluster/{directory}/{file} pulls {image} with "
                            f"imagePullPolicy {value}, so every container start asks "
                            f"GHCR; a content tag takes {GHCR_PULL_POLICY}"
                        )
    return found


def _reaches_images(base: str, path: str) -> bool:
    """Whether `path`, relative to the bundle directory `base`, lands under `DIR/images/`.

    A leading `/` names the bundle root, as Flux joins `spec.path` onto the artifact root.
    """
    joined = (
        posixpath.normpath(path.lstrip("/"))
        if path.startswith("/")
        else posixpath.normpath(posixpath.join(base, path))
    )
    return joined == IMAGES_DIR or joined.startswith(IMAGES_DIR + "/")


def _kustomize_paths(doc: dict) -> list[tuple[str, str]]:
    """Each path a kustomize `kustomization.yaml` document reads, with the field naming it."""
    found = [
        (field, entry)
        for field in ("resources", "components")
        for entry in doc.get(field) or []
        if isinstance(entry, str)
    ]
    found += [
        ("patches", patch["path"])
        for patch in doc.get("patches") or []
        if isinstance(patch, dict) and isinstance(patch.get("path"), str)
    ]
    return found


def paths_into_images(files: Mapping[str, str]) -> list[str]:
    """Each Kustomization path in the bundle `files` that reaches `DIR/images/`.

    That is a Flux Kustomization's `spec.path` in `flux/*.yaml`, read from the bundle root,
    and every `resources`, `components` and `patches[].path` entry of any
    `kustomization.yaml`, the flux index included, read from its directory. `../` and a
    leading `/` are resolved first, so `./cluster/../images/nut` and `/images/nut` count.
    A file that is not YAML, such as the bundle's `README.md`, holds no Kustomization and is
    not read.
    """
    found = []
    for path, text in sorted(files.items()):
        if not path.endswith((".yaml", ".yml")):
            continue
        parts = path.split("/")
        base = posixpath.dirname(path)
        for doc in yaml_fast.safe_load_all(text):
            if not isinstance(doc, dict):
                continue
            spec_path = as_object(doc.get("spec") or {}, "spec").get("path")
            if (
                parts[0] == FLUX_DIR
                and isinstance(spec_path, str)
                and _reaches_images("", spec_path)
            ):
                found.append(f"{path}: spec.path {spec_path}")
            if parts[-1] == KUSTOMIZATION:
                found += [
                    f"{path}: {field} {entry}"
                    for field, entry in _kustomize_paths(doc)
                    if _reaches_images(base, entry)
                ]
    return found


def check_images(
    tags: list[RenderedTag],
    bundle: Mapping[str, str],
    images: Mapping[str, BuiltImage],
    out: Path,
) -> None:
    """Refuse a render whose image refs or Kustomization paths break C1's image rules.

    Raises:
        RenderRefused: `out/images/` already holds a file, even when this render builds no
            image: a narrowed render would leave the stale contexts for the `images` job.
        RenderError: A rendered ref names a built image with a tag other than `tags.json`'s,
            a GHCR content-tag ref pulls `Always` or sets no policy, a ref of a pinned
            render has no digest, or a Kustomization path reaches `DIR/images/`.
    """
    if (out / IMAGES_DIR).is_dir() and any((out / IMAGES_DIR).iterdir()):
        raise RenderRefused(
            f"{out / IMAGES_DIR} already holds files; render into an empty --out"
        )
    directories = {name: f for t in tags for name, f in t.directories().items()}
    tag_map = {name: image.tag for name, image in images.items()}
    cluster_files = {
        f"{CLUSTER_DIR}/{name}/{file}": text
        for name, files in directories.items()
        for file, text in files.items()
    }
    problems = (
        ref_mismatches(directories, tag_map)
        + pull_policy_offences(directories)
        + paths_into_images({**cluster_files, **bundle})
    )
    if any(image.digest for image in images.values()):
        problems += [
            f"{file} names {ref} without a digest"
            for file, text in sorted(cluster_files.items())
            for ref in image_digests.unpinned(text)
        ]
    if problems:
        raise RenderError("\n".join(problems))
