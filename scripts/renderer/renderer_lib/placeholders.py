"""Placeholder mode: each secret reference renders as Flux's `${<key>}` (target slice R2).

`cluster` without `--secret-stubs` renders in placeholder mode, and with it in stub mode, R1's
shadow mode. `select_mode` makes that call, and no other flag does (C1 *Modes*).

A placeholder cannot be emitted before the escape, because the escape would escape it too. A
render therefore runs in three passes:

1. The context maps each secret key `K` to the sentinel `HOMELAB_SECRET__K__END`. Letters and
   underscores survive `default`, `indent`, `to_json` and `~` intact, and a sentinel is a
   valid YAML plain scalar, so a render the renderer parses itself still parses.
2. In a directory that substitutes, every `$` followed by `$`, by `{` or by a sentinel becomes
   `$$`. Flux reads `$$` as one literal `$`, so every run of dollars survives substitution as
   written.
3. In a directory that substitutes, every sentinel becomes `${K}`.

A directory substitutes when its key set, the keys whose sentinel its render holds, is not
empty. The unit is the Kustomization directory under `cluster/`, so `<tag>` and
`<tag>-deferred` each have their own set. A directory with an empty set is written exactly as
rendered, every `$` included: Flux applies it with no `postBuild` and never reads that `$` as
syntax. `PlaceholderRender.key_sets` is the one source for every reader that asks whether a
directory substitutes, and each reads it in process.

After pass 3, each document of a directory that substitutes is parsed, and a key whose `${K}`
is the entire parsed value of a scalar, in any style, joins the directory's standalone key
set. Flux types a substituted standalone value by its text, so the standalone-value guard
checks those keys' values where they are decrypted. `PlaceholderRender.standalone` holds the
sets, and `scripts/renderer/standalone_map.py` projects them into the guard's committed map.

A template a role lists in the defaults variable `render_sops_manifests` renders a Secret of a
multi-line key, which no placeholder can carry. Placeholder mode emits no document for it, and
drops it before pass 2, so its key counts in no key set and no standalone set. Stub mode still
renders it. `PlaceholderRender.sops_manifests` keeps each dropped file's sentinel render for the
`sops-manifest-entries` check in `sops_entries.py`.

`docs/deploy/homelab-render.md` is the operator's page.
"""

import enum
import json
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

import yaml

from lib import yaml_fast
from lib.json_types import as_object, as_list
from lib.repo_paths import JOB_FILES, K8S_ROLES
from renderer.renderer_lib.cluster import (
    KUSTOMIZATION,
    RenderedTag,
    kustomization_text,
    render_tag,
)
from renderer.renderer_lib.environment import RenderError
from renderer.renderer_lib.images import (
    BuiltImage,
    image_files,
    pin,
    render_images,
    role_tags,
)

SENTINEL_PREFIX = "HOMELAB_SECRET__"
SENTINEL_SUFFIX = "__END"

# The role defaults variable listing the manifests a placeholder render leaves out.
SOPS_MANIFESTS_VAR = "render_sops_manifests"

# The guard's committed map: each deploy tag to the keys standing alone in its render, every
# one of them. `scripts/renderer/standalone_map.py` writes it.
GUARD_MAP = JOB_FILES / "standalone_secret_keys.json"


def read_guard_map(path: Path = GUARD_MAP) -> dict[str, list[str]]:
    """The guard's map at `path`."""
    return json.loads(path.read_text())


def sops_manifests(tag: str, roles: Path = K8S_ROLES) -> list[str]:
    """The manifest basenames `tag`'s role lists in `render_sops_manifests`, from its defaults."""
    defaults = roles / tag / "defaults" / "main.yml"
    if not defaults.is_file():
        return []
    values = as_object(yaml_fast.safe_load(defaults.read_text()) or {}, str(defaults))
    listed = as_list(
        values.get(SOPS_MANIFESTS_VAR) or [], f"{defaults} {SOPS_MANIFESTS_VAR}"
    )
    return [str(name) for name in listed]


def exclude_sops_manifests(
    rendered: RenderedTag, names: Iterable[str]
) -> tuple[RenderedTag, dict[str, str | None]]:
    """`rendered` without the files `names`, and each name mapped to the text it dropped.

    The kustomization is rebuilt without the dropped files. A name the render wrote no file
    for maps to None. The deferred directory is left as it is.
    """
    names = set(names)
    if not names:
        return rendered, {}
    dropped = {name: rendered.files.get(name) for name in sorted(names)}
    kept = {
        name: text
        for name, text in rendered.files.items()
        if name not in names and name != KUSTOMIZATION
    }
    kept[KUSTOMIZATION] = kustomization_text(list(kept))
    return replace(rendered, files=kept), dropped


class Mode(enum.Enum):
    """The two render modes of `cluster`."""

    STUB = "stub"
    PLACEHOLDER = "placeholder"


def select_mode(secret_stubs: Path | None) -> Mode:
    """Stub mode when a stub file is passed, placeholder mode when none is (C1 *Modes*)."""
    return Mode.PLACEHOLDER if secret_stubs is None else Mode.STUB


def sentinel(key: str) -> str:
    """The sentinel that stands in for secret key `key` until pass 3."""
    return f"{SENTINEL_PREFIX}{key}{SENTINEL_SUFFIX}"


def sentinel_key(text: str) -> str | None:
    """The secret whose sentinel is the whole of `text`, or None for any other text."""
    key = text.removeprefix(SENTINEL_PREFIX).removesuffix(SENTINEL_SUFFIX)
    whole = text == sentinel(key) and SENTINEL_PREFIX not in key
    return key if whole else None


def placeholder_vars(keys: Iterable[str]) -> dict[str, object]:
    """The overrides of a placeholder render: each key's sentinel.

    No template reads a live fact, so a placeholder render, like the stub file, pins none.
    """
    return {key: sentinel(key) for key in keys}


def _pieces(text: str) -> Iterator[tuple[str, str | None]]:
    """`text` as Flux's parser reads it, piece by piece, as `(text, reference body)`.

    A literal piece has the body None and its text with each `$$` read as one `$`. A
    reference piece carries its `${...}` text and its body. Flux's parser opens a reference
    only on `${` (fluxcd/pkg `envsubst/parse`), so each `$$` pairs before a `${` is looked for.
    """
    i, start, end = 0, 0, len(text)
    while i < end:
        if text[i] != "$":
            i += 1
        elif text.startswith("$$", i):
            yield text[start:i] + "$", None
            i = start = i + 2
        elif text.startswith("${", i):
            close = text.find("}", i + 2)
            close = end if close < 0 else close
            yield text[start:i], None
            yield text[i : close + 1], text[i + 2 : close]
            i = start = close + 1
        else:
            i += 1
    yield text[start:], None


def references(text: str) -> Iterator[str]:
    """The body of every `${...}` Flux reads as a reference in `text`."""
    return (body for _, body in _pieces(text) if body is not None)


def adjacent_references(text: str) -> Iterator[tuple[str, ...]]:
    """The bodies of each run of two or more references in `text` with no text between them."""
    run: list[str] = []
    for piece, body in _pieces(text):
        if body is not None:
            run.append(body)
        elif piece:
            if len(run) > 1:
                yield tuple(run)
            run = []
    if len(run) > 1:
        yield tuple(run)


def strings(node: object) -> Iterator[str]:
    """Every string in a parsed document `node`, mapping keys included."""
    if isinstance(node, str):
        yield node
    elif isinstance(node, (dict, list, tuple)):
        for item in node.items() if isinstance(node, dict) else node:
            yield from strings(item)


def substitute(text: str, values: Mapping[str, str]) -> str:
    """`text` as Flux's substitution leaves it: each reference to a key of `values` replaced.

    Every `$$` becomes `$`, and a reference to any other name keeps its text. A value is
    inserted as it is, and never read for references itself.
    """
    return "".join(
        values.get(body, piece) if body is not None else piece
        for piece, body in _pieces(text)
    )


# A line that separates two YAML documents, kept whole by `re.split`.
DOCUMENT_SEPARATOR = re.compile(r"(^---[ \t]*(?:\n|$))", re.MULTILINE)
# kustomize-controller skips substitution on a resource whose label or annotation of this
# name is `disabled`. The Flux CRDs in the `flux` tag carry it.
SUBSTITUTE_OPT_OUT = "kustomize.toolkit.fluxcd.io/substitute"


def substitution_disabled(doc: str) -> bool:
    """Whether Flux skips substitution on the resource `doc`, by its label or annotation."""
    if SUBSTITUTE_OPT_OUT not in doc:
        return False
    try:
        obj = yaml_fast.safe_load(doc)
    except yaml.YAMLError:
        return False
    meta = as_object(
        (obj.get("metadata") if isinstance(obj, dict) else None) or {}, "metadata"
    )
    return any(
        as_object(meta.get(field) or {}, str(field)).get(SUBSTITUTE_OPT_OUT)
        == "disabled"
        for field in ("labels", "annotations")
    )


def documents(text: str) -> list[tuple[str, str]]:
    """Each YAML document of a rendered file as `(Kind/name, text)`, in order."""
    pieces, current = [], []
    for line in text.splitlines(keepends=True):
        if line.rstrip() == "---":
            pieces.append("".join(current))
            current = []
        else:
            current.append(line)
    pieces.append("".join(current))
    found = []
    for piece in pieces:
        if not piece.strip():
            continue
        try:
            obj = yaml_fast.safe_load(piece)
        except yaml.YAMLError:
            obj = None
        if isinstance(obj, dict):
            meta = as_object(obj.get("metadata") or {}, "metadata")
            found.append((f"{obj.get('kind')}/{meta.get('name')}", piece))
        else:
            found.append(("no document", piece))
    return found


class Sentinels:
    """Finds the sentinels of a fixed key list in rendered text, and runs passes 2 and 3."""

    def __init__(self, keys: Iterable[str]) -> None:
        self._key_of = {sentinel(key): key for key in keys}
        # Longest first, so a key that is a prefix of another cannot claim its sentinel.
        alternation = "|".join(
            re.escape(s) for s in sorted(self._key_of, key=len, reverse=True)
        )
        self._sentinel = re.compile(alternation or r"(?!)")
        self._escapable = re.compile(r"\$(?=\$|\{|" + (alternation or r"(?!)") + ")")

    def key_set(self, files: dict[str, str]) -> frozenset[str]:
        """The keys whose sentinel appears in any of `files`."""
        return frozenset(
            self._key_of[m.group(0)]
            for text in files.values()
            for m in self._sentinel.finditer(text)
        )

    def standalone_keys(self, files: dict[str, str]) -> frozenset[str]:
        """The keys whose `${K}` is the whole parsed value of a scalar in any of `files`.

        `files` are a directory's files after pass 3. A mapping key counts as a scalar too.

        Raises:
            RenderError: A file does not parse as YAML, so its uses cannot be read.
        """
        placeholders = {"${" + key + "}": key for key in self._key_of.values()}
        found: set[str] = set()

        def walk(node: object) -> None:
            if isinstance(node, dict):
                for key, value in node.items():
                    walk(key)
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)
            elif isinstance(node, str) and node in placeholders:
                found.add(placeholders[node])

        for name, text in files.items():
            try:
                for document in yaml_fast.safe_load_all(text):
                    walk(document)
            except yaml.YAMLError as exc:
                raise RenderError(f"{name} does not parse after pass 3: {exc}") from exc
        return frozenset(found)

    def resolve(self, text: str) -> str:
        """Passes 2 and 3 on plain text: C1's escape, then each sentinel as `${key}`.

        A `$` followed by `$`, by `{` or by a sentinel becomes `$$`. Host mode calls this on
        a declared output and a compose file (host_outputs.py), which are no YAML
        stream and have no Flux opt-out.
        """
        return self._sentinel.sub(
            lambda m: "${" + self._key_of[m.group(0)] + "}",
            self._escapable.sub("$$", text),
        )

    def finish(self, text: str) -> str:
        """Passes 2 and 3 on one file of a directory that substitutes.

        A document Flux does not substitute keeps its text, because Flux would never read
        an escape there. A sentinel left in it fails rule 2.
        """
        return "".join(
            piece
            if DOCUMENT_SEPARATOR.fullmatch(piece) or substitution_disabled(piece)
            else self.resolve(piece)
            for piece in DOCUMENT_SEPARATOR.split(text)
        )


@dataclass(frozen=True)
class PlaceholderRender:
    """A placeholder render after all three passes.

    Attributes:
        tags: Each rendered tag, its files holding placeholders where its directory
            substitutes.
        key_sets: Each directory name under `cluster/` mapped to its placeholder key set.
            A directory substitutes exactly when its set is not empty.
        standalone: Each directory name mapped to its standalone key set, the subset of its
            key set whose placeholder is the whole value of a scalar.
        sops_manifests: Each rendered tag with `render_sops_manifests` entries, mapped to
            each entry's sentinel render, which no directory holds; None where the role
            rendered no such file.
        images: Each image the rendered tags' roles build, or every one under `all_images`,
            for `DIR/images/`. Empty for a render built from fixtures.
    """

    tags: list[RenderedTag]
    key_sets: dict[str, frozenset[str]]
    standalone: dict[str, frozenset[str]]
    sops_manifests: dict[str, dict[str, str | None]] = field(default_factory=dict)
    images: dict[str, BuiltImage] = field(default_factory=dict)

    def substituting(self) -> list[str]:
        """The sorted names of the directories that substitute."""
        return sorted(name for name, keys in self.key_sets.items() if keys)


def apply_placeholders(
    rendered: list[RenderedTag],
    keys: Iterable[str],
    sops: dict[str, dict[str, str | None]] | None = None,
) -> PlaceholderRender:
    """Run passes 2 and 3 over sentinel renders, directory by directory, and find standalone uses.

    `sops` is the `render_sops_manifests` files already dropped from `rendered`, passed
    through to `PlaceholderRender.sops_manifests`.

    Raises:
        RenderError: A file of a directory that substitutes does not parse after pass 3.
    """
    sentinels = Sentinels(keys)
    tags, key_sets, standalone = [], {}, {}
    for tag in rendered:
        finished = {}
        for name, files in tag.directories().items():
            key_sets[name] = sentinels.key_set(files)
            if key_sets[name]:
                finished[name] = {f: sentinels.finish(t) for f, t in files.items()}
                standalone[name] = sentinels.standalone_keys(finished[name])
            else:
                finished[name] = dict(files)
                standalone[name] = frozenset()
        tags.append(tag.with_directories(finished))
    return PlaceholderRender(tags, key_sets, standalone, sops or {})


def render_placeholders(
    tags: list[str],
    keys: list[str],
    entries: Callable[[str], list[str]] = sops_manifests,
    contexts: Callable[[dict, list[str] | None], dict[str, BuiltImage]] = render_images,
    roles: Path = K8S_ROLES,
    all_images: bool = False,
    digests: Mapping[str, str] | None = None,
) -> PlaceholderRender:
    """Render every one of `tags` in placeholder mode, and the contexts of the images they build.

    Each tag's `render_sops_manifests` files, as `entries` reads them, are dropped before
    pass 2. The image contexts, as `contexts` renders them, render first with the same
    sentinels, and each tag's refs read their tags, pinned by `digests` unless it is None.
    Only the roles among `tags` build, or every builder role under `all_images`. A test passes
    its own `entries` and `contexts`, and its own `roles` tree for the tags' templates.

    Raises:
        RenderError: A template fails to render, or an image context holds a secret's
            sentinel. CI builds a context in the open, so no context may read a secret.
        ValueError: `digests` lacks an image.
    """
    overrides = placeholder_vars(keys)
    images = contexts(overrides, None if all_images else list(tags))
    if digests is not None:
        images = pin(images, digests)
    leaked = Sentinels(keys).key_set(image_files(images))
    if leaked:
        raise RenderError(
            f"an image context reads the secrets {sorted(leaked)}. CI builds every context "
            "in the open, so move the secret out of the build into the pod's environment"
        )
    rendered, sops = [], {}
    for tag in tags:
        kept, dropped = exclude_sops_manifests(
            render_tag(tag, overrides, role_tags(images, tag, roles), roles),
            entries(tag),
        )
        rendered.append(kept)
        if dropped:
            sops[tag] = dropped
    return replace(apply_placeholders(rendered, keys, sops), images=images)
