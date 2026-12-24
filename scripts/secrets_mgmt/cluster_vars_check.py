"""The assertions of `cluster_vars.py check`, over file text alone (target slice D3).

Every function here reads text or parsed data and returns problem lines. Nothing opens a
process, decrypts or renders, so CI can run all of it without an age key. `cluster_vars.py`
gathers the inputs (the files, their base versions, the render's expectations) and calls these.

The cluster files are three kinds:

- the cluster file `secrets/cluster-vars.sops.env`, a SOPS dotenv whose metadata SOPS
  writes as plain `sops_*` lines;
- one SOPS manifest per `render_sops_manifests` entry under `secrets/cluster-manifests/`,
  a Secret whose `data` and `stringData` values alone are encrypted;
- `secrets/cluster-vars.source`, plaintext freshness evidence: one line per key held in
  the other two, naming the key, the SHA-256 of its ciphertext in `secrets.yml`, and, for a
  manifest's key, the manifest's file name. The ciphertext is public, so the digest exposes
  nothing. The third field lets `check --no-render` see which manifest a key belongs to.
"""

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

import yaml


from lib import secret_store, yaml_fast
from lib.json_types import as_list, as_object, text_or

# Printed after every failing check: deleting a dropped key's line by hand keeps the names green and
# breaks the SOPS MAC.
FIX = (
    "The only fix is `cluster_vars.py write` (operator-only). A hand edit of a cluster file "
    "breaks its SOPS MAC, and kustomize-controller then refuses to decrypt it."
)
# A `${` inside a decrypted value stays literal when the resource carries this annotation as
# `disabled`.
SUBSTITUTE_OPT_OUT = "kustomize.toolkit.fluxcd.io/substitute"
SOPS_PREFIX = "sops_"
MANIFEST_SUFFIX = ".sops.yaml"
_ENC_TYPE = re.compile(r",type:(\w+)\]$")


@dataclass(frozen=True)
class Tree:
    """The repo-relative paths `cluster_vars.py` reads and writes, under one root.

    Attributes:
        root: The repository root; a test passes a fixture tree.
    """

    root: Path

    @property
    def secrets_dir(self) -> Path:
        return self.root / "secrets"

    @property
    def sops_config(self) -> Path:
        return self.secrets_dir / ".sops.yaml"

    @property
    def secrets(self) -> Path:
        return self.secrets_dir / "secrets.yml"

    @property
    def cluster_file(self) -> Path:
        return self.secrets_dir / "cluster-vars.sops.env"

    @property
    def source(self) -> Path:
        return self.secrets_dir / "cluster-vars.source"

    @property
    def manifests(self) -> Path:
        return self.secrets_dir / "cluster-manifests"

    def manifest_files(self) -> list[Path]:
        """The SOPS manifests present, sorted."""
        return sorted(self.manifests.glob("*" + MANIFEST_SUFFIX))

    def rel(self, path: Path) -> str:
        """`path` relative to the root, as git names it."""
        return path.relative_to(self.root).as_posix()


@dataclass(frozen=True)
class ManifestEntry:
    """One `render_sops_manifests` entry, as the placeholder render saw it.

    Attributes:
        tag: The deploy tag whose role lists the entry.
        entry: The rendered file's basename, as the role lists it.
        text: The entry's sentinel render. Its apiVersion, kind, metadata, type and data-key
            names are those of the stub render, because only the values differ.
        keys: The `SOPS_MANIFEST_KEYS` keys the render names.
    """

    tag: str
    entry: str
    text: str
    keys: frozenset[str]

    @property
    def name(self) -> str:
        """The manifest's file name under `secrets/cluster-manifests/`."""
        # DECIDED: `<tag>.<entry stem>.sops.yaml`. The tag alone would collide on a role with
        # two entries, and a tag holds no dot, so the name splits back into both halves.
        # D3.3c's copy into `cluster/<tag>/` reads this property rather than rebuilding it.
        return f"{self.tag}.{self.entry.removesuffix('.yaml')}{MANIFEST_SUFFIX}"


@dataclass(frozen=True)
class Placement:
    """One resource of the cluster render that Flux substitutes into, parsed.

    Attributes:
        where: The resource as `<directory>/<file> <Kind>/<name>`.
        document: The resource, each reference as `${key}`.
        keys: The keys of `Expected.keys` it references.
    """

    where: str
    document: object
    keys: frozenset[str]


@dataclass(frozen=True)
class Expected:
    """What the cluster render requires of the cluster files.

    Attributes:
        keys: Every placeholder across every tag's render.
        standalone: The subset of `keys` with a standalone use somewhere.
        manifests: One entry per `render_sops_manifests` entry.
        placements: Each resource Flux substitutes a key of `keys` into.
        whole: The keys a `render_sops_manifests` entry names. Each ships in the binary format.
    """

    keys: frozenset[str]
    standalone: frozenset[str]
    manifests: tuple[ManifestEntry, ...]
    placements: tuple[Placement, ...] = ()
    whole: frozenset[str] = frozenset()


def dotenv_pairs(text: str) -> dict[str, str]:
    """Each `key=value` line of a dotenv file; any other line is skipped.

    A skipped line is never named by its text, which could be a value: `ciphertext_problems`
    reports it by line number instead.
    """
    pairs = {}
    for line in text.splitlines():
        if "=" not in line or line.lstrip().startswith("#"):
            continue
        key, _, value = line.partition("=")
        pairs[key] = value
    return pairs


def dotenv_names(text: str) -> set[str]:
    """The value keys of a SOPS dotenv, less SOPS's own `sops_*` metadata lines."""
    return {k for k in dotenv_pairs(text) if not is_sops_metadata(k)}


def _is_ciphertext(value: object) -> bool:
    return isinstance(value, str) and value.startswith("ENC[") and value.endswith("]")


def _manifest_values(obj: dict) -> dict[str, object]:
    """Each `data` or `stringData` value of a parsed manifest, as `field.key`."""
    found = {}
    for field in ("data", "stringData"):
        for key, value in (obj.get(field) or {}).items():
            found[f"{field}.{key}"] = value
    return found


def _load_manifest(label: str, text: str) -> tuple[dict | None, list[str]]:
    try:
        obj = yaml_fast.safe_load(text)
    except yaml.YAMLError as exc:
        return None, [f"{label} does not parse as YAML: {exc}"]
    if not isinstance(obj, dict):
        return None, [f"{label} is not a YAML mapping"]
    return obj, []


def is_dotenv(path: Path | str) -> bool:
    """Whether `path` names a dotenv, or a value file `secret_store.dotenv_form` makes one of."""
    return str(path).endswith((".env", secret_store.WHOLE_SUFFIX))


# Metadata lines the pinned SOPS writes into a dotenv for a cluster creation rule, each with its
# value's shape; any other `sops_` line is a value line in disguise.
_AGE_ARMOR = (
    r"-----BEGIN AGE ENCRYPTED FILE-----(\\n[A-Za-z0-9+/=_-]+(?: [A-Za-z0-9+/=_-]+)*)+"
    r"\\n-----END AGE ENCRYPTED FILE-----(\\n)?"
)
_SOPS_METADATA: dict[str, re.Pattern[str]] = {
    r"sops_mac": re.compile(r"ENC\[AES256_GCM,[^\]]*\]"),
    r"sops_lastmodified": re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ"),
    r"sops_version": re.compile(r"\d+\.\d+\.\d+"),
    r"sops_unencrypted_suffix": re.compile(r"_unencrypted"),
    r"sops_age__list_\d+__map_recipient": re.compile(r"age1[a-z0-9]+"),
    r"sops_age__list_\d+__map_enc": re.compile(_AGE_ARMOR),
}


def is_sops_metadata(name: str, value: str | None = None) -> bool:
    """Whether `name` is a line SOPS writes into a dotenv, with `value` (if given) in its shape."""
    for pattern, shape in _SOPS_METADATA.items():
        if re.fullmatch(pattern, name):
            return value is None or shape.fullmatch(value) is not None
    return False


def _stray_lines(label: str, text: str, dotenv: bool) -> list[str]:
    """Lines a cluster file holds that no `write` produces, by line number, never quoted.

    SOPS writes no comment into either kind, and no blank line or bare word into a dotenv. A
    comment is invisible to every parsed check, so a value pasted into one would otherwise
    pass them all.
    """
    out = []
    first: dict[str, int] = {}
    for number, line in enumerate(text.splitlines(), 1):
        if line.strip().startswith("#") or (not dotenv and re.search(r"\s#", line)):
            out.append(f"{label}: line {number} is a comment, which sops never writes")
        elif dotenv and not (line.partition("=")[0].strip() and "=" in line):
            out.append(f"{label}: line {number} is not a `key=value` line")
        elif dotenv:
            earlier = first.setdefault(line.partition("=")[0], number)
            if earlier != number:
                out.append(f"{label}: line {number} repeats the key of line {earlier}")
    return out + ([] if dotenv else _repeated_yaml_keys(label, text))


def _repeated_yaml_keys(label: str, text: str) -> list[str]:
    """Each mapping key a manifest repeats, by line number; the loader keeps only the last."""
    try:
        root = yaml.compose(text, Loader=yaml_fast.Loader)
    except yaml.YAMLError:
        return []  # `_load_manifest` reports it.
    out, stack = [], [root]
    while stack:
        node = stack.pop()
        if isinstance(node, yaml.SequenceNode):
            stack.extend(node.value)
        elif isinstance(node, yaml.MappingNode):
            seen: dict[object, int] = {}
            for key, value in node.value:
                stack.append(value)
                if not isinstance(key, yaml.ScalarNode):
                    continue
                line = key.start_mark.line + 1
                if seen.setdefault(key.value, line) != line:
                    out.append(
                        f"{label}: line {line} repeats the key of line {seen[key.value]}"
                    )
    return sorted(out)


def ciphertext_problems(label: str, text: str, dotenv: bool) -> list[str]:
    """The values of one cluster file that are not `ENC[...]` strings, named never quoted.

    A dotenv `sops_` line passes only when it is one of SOPS's own metadata lines, name and
    value shape both, and a comment or a line that is no `key=value` fails in either kind.
    """
    out = _stray_lines(label, text, dotenv)
    if dotenv:
        pairs = dotenv_pairs(text)
        bad = sorted(
            k
            for k, v in pairs.items()
            if not k.startswith(SOPS_PREFIX) and not _is_ciphertext(v)
        )
        out += [
            f"{label}: {k} is a `sops_` line SOPS does not write"
            for k, v in sorted(pairs.items())
            if k.startswith(SOPS_PREFIX) and not is_sops_metadata(k, v)
        ]
    else:
        obj, problems = _load_manifest(label, text)
        if obj is None:
            return out + problems
        bad = sorted(
            k for k, v in _manifest_values(obj).items() if not _is_ciphertext(v)
        )
    return out + [f"{label}: {key} is not SOPS ciphertext" for key in bad]


def _mac_fields(text: str, dotenv: bool) -> tuple[object, object, object]:
    """(the content outside SOPS metadata, the MAC, `lastmodified`) of one cluster file."""
    if dotenv:
        pairs = dotenv_pairs(text)
        body = sorted((k, v) for k, v in pairs.items() if not is_sops_metadata(k))
        return body, pairs.get("sops_mac"), pairs.get("sops_lastmodified")
    obj = as_object(yaml_fast.safe_load(text) or {}, "cluster file")
    meta = as_object(obj.pop("sops", None) or {}, "sops metadata")
    return obj, meta.get("mac"), meta.get("lastmodified")


def mac_proxy_problems(
    label: str, text: str, base: str | None, dotenv: bool
) -> list[str]:
    """A cluster file whose content moved since `base` while its MAC or `lastmodified` did not.

    SOPS rewrites both lines on every write, and a hand edit leaves both as they were, so this
    stands in for "the file decrypts", which CI cannot test without a key. A file absent from
    the base is exempt.
    """
    if base is None:
        return []
    try:
        now, then = _mac_fields(text, dotenv), _mac_fields(base, dotenv)
    except yaml.YAMLError, ValueError:
        return [f"{label} or its base version does not parse"]
    if now[0] == then[0]:
        return []
    stale = [name for name, i in (("MAC", 1), ("lastmodified", 2)) if now[i] == then[i]]
    if not stale:
        return []
    return [
        f"{label} changed since its base, and its {' and '.join(stale)} did not: it was "
        "edited by hand, not written by sops"
    ]


def file_recipients(text: str, dotenv: bool) -> set[str]:
    """The age recipients recorded in one SOPS file's metadata."""
    if dotenv:
        return {
            v
            for k, v in dotenv_pairs(text).items()
            if re.fullmatch(r"sops_age__list_\d+__map_recipient", k)
        }
    obj = as_object(yaml_fast.safe_load(text) or {}, "SOPS file")
    sops = as_object(obj.get("sops") or {}, "sops")
    return {
        text_or(as_object(entry, "sops age entry").get("recipient"))
        for entry in as_list(sops.get("age") or [], "sops age list")
    }


def rule_recipients(sops_config: str, rel_to_config: str) -> set[str] | None:
    """The `age:` list of the creation rule SOPS picks for a path relative to `secrets/`.

    SOPS matches each rule's `path_regex` in order and takes the first match
    (`parseCreationRuleForFile` in sops `config/config.go`). None when no rule matches.
    """
    config = as_object(yaml_fast.safe_load(sops_config) or {}, "sops config")
    for item in as_list(config.get("creation_rules") or [], "creation_rules"):
        rule = as_object(item, "creation rule")
        if re.search(text_or(rule.get("path_regex")), rel_to_config):
            return {key.strip() for key in str(rule.get("age", "")).split(",") if key}
    return None


def recipient_problems(label: str, have: set[str], want: set[str] | None) -> list[str]:
    """A cluster file whose recipients are not exactly its own rule's full `age:` list."""
    if want is None:
        return [f"{label} matches no creation rule in secrets/.sops.yaml"]
    if have == want:
        return []
    return [
        f"{label} is encrypted to {len(have)} recipient(s), its rule lists {len(want)}; "
        f"{len(want - have)} missing and {len(have - want)} not on the rule"
    ]


@dataclass(frozen=True)
class SourceLine:
    """One `.source` line.

    Attributes:
        digest: The SHA-256 of the key's `ENC[...]` string in `secrets.yml`.
        manifest: The manifest's file name for a manifest's key; None for a dotenv key.
    """

    digest: str
    manifest: str | None = None


_SOURCE_DIGEST = re.compile(r"[0-9a-f]{64}")


def _source_fields(text: str) -> Iterable[tuple[int, list[str]]]:
    """Each `.source` data line as (its line number, its whitespace-split fields)."""
    for number, line in enumerate(text.splitlines(), 1):
        if line.strip() and not line.startswith("#"):
            yield number, line.split()


def parse_source(text: str) -> dict[str, SourceLine]:
    """The `.source` lines by key; comments and malformed lines (`source_problems`) skipped."""
    fields = (f for _, f in _source_fields(text) if len(f) in (2, 3))
    return {key: SourceLine(hashed, *rest) for key, hashed, *rest in fields}


def source_problems(text: str) -> list[str]:
    """Each `.source` line not `<key> <sha256> [<manifest>]`, by number, never quoted."""
    return [
        f".source line {number} is not `<key> <sha256> [<manifest>]`"
        for number, fields in _source_fields(text)
        if len(fields) not in (2, 3) or not _SOURCE_DIGEST.fullmatch(fields[1])
    ]


SOURCE_HEADER = (
    "# Written by scripts/secrets_mgmt/cluster_vars.py write. Never edit by hand.\n"
    "# <key> <sha256 of its ENC[...] string in secrets.yml> [<manifest it is in>]\n"
)


def source_text(lines: dict[str, SourceLine]) -> str:
    """The `.source` file for `lines`, sorted by key so a no-change write is byte-identical."""
    body = "".join(
        " ".join(filter(None, (key, line.digest, line.manifest))) + "\n"
        for key, line in sorted(lines.items())
    )
    return SOURCE_HEADER + body


def hash_problems(
    source: dict[str, SourceLine], ciphertexts: dict[str, str]
) -> list[str]:
    """Each `.source` key whose digest no longer matches its ciphertext in `secrets.yml`."""
    out = []
    for key, line in sorted(source.items()):
        if key not in ciphertexts:
            out.append(f".source names {key}, which secrets.yml no longer holds")
        elif secret_store.digest(ciphertexts[key]) != line.digest:
            out.append(
                f"{key} changed in secrets.yml since the cluster files were written"
            )
    return out


def coverage_problems(
    source: dict[str, SourceLine], dotenv: set[str], manifests: Iterable[str]
) -> list[str]:
    """Where `.source` and the cluster files disagree on which keys they hold.

    `.source`'s dotenv keys must equal the dotenv's keys, and its manifest fields must name
    exactly the manifests present, each at least once.
    """
    out = []
    recorded = {k for k, line in source.items() if line.manifest is None}
    for key in sorted(dotenv - recorded):
        out.append(f".source does not cover {key}, which the cluster file holds")
    for key in sorted(recorded - dotenv):
        out.append(f".source names {key}, which the cluster file does not hold")
    present = set(manifests)
    named = {line.manifest for line in source.values() if line.manifest}
    for name in sorted(present - named):
        out.append(f".source names no key of the manifest {name}")
    for name in sorted(named - present):
        out.append(f".source names the manifest {name}, which does not exist")
    return out


def names_problems(dotenv: set[str], keys: frozenset[str]) -> list[str]:
    """Where the dotenv's key names differ from the render's placeholder set."""
    out = [
        f"the cluster render references {k}, and the cluster file does not hold it"
        for k in sorted(keys - dotenv)
    ]
    out += [
        f"the cluster file holds {k}, and no cluster render references it"
        for k in sorted(dotenv - keys)
    ]
    return out


def manifest_set_problems(
    entries: Iterable[ManifestEntry], present: Iterable[str]
) -> list[str]:
    """Where the manifests present differ from one per `render_sops_manifests` entry."""
    want = {e.name: e for e in entries}
    have = set(present)
    out = [
        f"no manifest {name} for {want[name].tag}'s entry {want[name].entry}"
        for name in sorted(want.keys() - have)
    ]
    out += [
        f"the manifest {name} matches no render_sops_manifests entry"
        for name in sorted(have - want.keys())
    ]
    return out


def source_mapping_problems(
    source: dict[str, SourceLine], entries: Iterable[ManifestEntry]
) -> list[str]:
    """Where `.source` files a manifest's keys under another manifest, or not at all."""
    out = []
    for entry in entries:
        filed = {k for k, line in source.items() if line.manifest == entry.name}
        if filed != entry.keys:
            out.append(
                f".source files {sorted(filed)} under {entry.name}, whose template "
                f"names {sorted(entry.keys)}"
            )
    return out


def _structure(obj: dict) -> dict:
    """The plaintext shape `check` compares: everything but the values and the opt-out."""
    meta = dict(obj.get("metadata") or {})
    annotations = {
        k: v
        for k, v in (meta.get("annotations") or {}).items()
        if k != SUBSTITUTE_OPT_OUT
    }
    meta.pop("annotations", None)
    if annotations:
        meta["annotations"] = annotations
    return {
        "apiVersion": obj.get("apiVersion"),
        "kind": obj.get("kind"),
        "metadata": meta,
        "type": obj.get("type"),
        "data": sorted(obj.get("data") or {}),
        "stringData": sorted(obj.get("stringData") or {}),
    }


def manifest_problems(name: str, text: str, rendered: str | None) -> list[str]:
    """One manifest's annotation, `type:str` and, when `rendered` is given, structure.

    Args:
        name: The manifest's file name.
        text: The manifest as committed.
        rendered: Its entry's sentinel render, or None to skip the structure comparison.
    """
    obj, out = _load_manifest(name, text)
    if obj is None:
        return out
    annotations = (obj.get("metadata") or {}).get("annotations") or {}
    if annotations.get(SUBSTITUTE_OPT_OUT) != "disabled":
        out.append(f"{name} lacks the annotation {SUBSTITUTE_OPT_OUT}: disabled")
    for key, value in sorted(_manifest_values(obj).items()):
        found = _ENC_TYPE.search(value) if isinstance(value, str) else None
        if found and found.group(1) != "str":
            out.append(
                f"{name}: {key} was encrypted from a {found.group(1)}, not a string"
            )
    if rendered is not None:
        want, _ = _load_manifest(name, rendered)
        if want is not None and _structure(obj) != _structure(want):
            out.append(f"{name} no longer matches the structure its template renders")
    return out


def check_tree(
    tree: Tree,
    expected: Expected | None,
    base: Callable[[Path], str | None],
) -> list[str]:
    """Every `check` assertion over `tree`; empty when clean.

    Args:
        tree: The tree to read.
        expected: The render's expectations, or None for `--no-render`, which skips the
            assertions that need one: the file's existence, its names, the manifest set, the
            `.source` mapping and each manifest's structure.
        base: Returns a file's base version, or None where the base has no such file.
    """
    out = []
    exists = tree.cluster_file.is_file()
    manifests = tree.manifest_files()
    present = {path.name for path in manifests}
    if expected is not None and not exists:
        out.append(f"{tree.rel(tree.cluster_file)} does not exist")
    config = tree.sops_config.read_text()
    for path in ([tree.cluster_file] if exists else []) + manifests:
        label, text, dotenv = tree.rel(path), path.read_text(), is_dotenv(path)
        out += ciphertext_problems(label, text, dotenv)
        out += mac_proxy_problems(label, text, base(path), dotenv)
        want = rule_recipients(config, path.relative_to(tree.secrets_dir).as_posix())
        out += recipient_problems(label, file_recipients(text, dotenv), want)
    rendered = {e.name: e.text for e in expected.manifests} if expected else {}
    for path in manifests:
        out += manifest_problems(path.name, path.read_text(), rendered.get(path.name))
    source_file = tree.source.read_text() if tree.source.is_file() else ""
    source = parse_source(source_file)
    out += source_problems(source_file)
    held = dotenv_names(tree.cluster_file.read_text()) if exists else set()
    own = secret_store.value_names(tree.secrets_dir)
    out += [
        f"{key} has its own file under {secret_store.VALUES_PATH}, and the cluster files "
        "still hold it"
        for key in sorted(own & (held | source.keys()))
    ]
    try:
        stored = secret_store.ciphertexts(tree.secrets_dir)
    except secret_store.DuplicateSecret as exc:
        return [*out, str(exc)]
    out += hash_problems({k: v for k, v in source.items() if k not in own}, stored)
    out += coverage_problems(source, held, present)
    if expected is not None:
        # An absent file has already said so once; a line per missing key adds nothing.
        if exists:
            out += names_problems(held - own, expected.keys - own)
        out += manifest_set_problems(expected.manifests, present)
        out += source_mapping_problems(
            source, (e for e in expected.manifests if e.name in present)
        )
    return out
