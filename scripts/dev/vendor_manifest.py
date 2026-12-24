#!/usr/bin/env python3
"""Vendor an upstream manifest or Traefik plugin into a role, pinned to a sha256 of its bytes.

A role that applies an upstream manifest through Flux keeps the file byte for byte under
`files/upstream/` (docs/deploy/homelab-render.md, *Vendored upstream manifests*), because the renderer reads only the git
tree. Its `defaults/main.yml` pins each file in a list whose key ends `vendored_manifests`:

    metallb_vendored_manifests:
      - name: metallb-native.yaml        # the file under files/upstream/; first key of the item
        url: "https://.../{{ k3s_metallb_version }}/config/manifests/metallb-native.yaml"
        fetched_url: "https://.../v0.16.0/config/manifests/metallb-native.yaml"
        sha256: "<hex>"

`url` renders from the same defaults file, so a Renovate bump of the version key changes it.
`fetched_url` and `sha256` record what the tool last fetched. A bump that nobody refreshed
therefore leaves `url` and `fetched_url` apart, and `check_tree` names that as well as a file
whose bytes differ from `sha256`. `tests/k8s/flux/test_vendored_manifests_match_their_pins.py`
runs `check_tree` over the real tree.

The item also matches `asset_pins.py`'s list shape (`url` beside `sha256`), so its fetch-and-check
covers these pins too. Its `--refresh` rewrites the digest only, which leaves the file and
`fetched_url` behind and fails the check; refresh a vendored pin with this script instead.

A Traefik plugin is a source tree, so its item sits in a list whose key ends `vendored_plugins`
and its `url` serves a release `.tar.gz`. The tool keeps the files `plugin_files` selects under
`files/plugins/<name>/`, and `tree_sha256` pins them (`tree_digest`). It leaves the archive
itself unpinned, because GitHub does not promise that a tag's archive keeps its bytes.

The refresh fetches the rendered `url`, writes the file, and rewrites `fetched_url` and the digest
in the item. When the rendered URL equals `fetched_url`, the download must hash to the pinned
digest, or nothing is written: upstream changed bytes under a URL the pin already names. When
the URL moved, the first download is trusted, as `asset_pins.py --refresh` trusts it, because
upstream publishes no checksum for these files. That trust needs TLS to the named host, so the
refresh fetches only an `https://` URL and the check refuses a pin with any other scheme;
urllib alone would also open `http://`, `ftp://` and `file://`. Of a manifest it prints each object the old file
held and the new one lacks, keyed by API group, kind, namespace and name, so a version
graduation is not a removal. With `prune: false` on the plumbing tags such an object stays
live, and the bump PR names how it is removed.

No test fetches anything; the suite runs under `-p leakguard`. Run the refresh by hand.

Usage:
    uv run python scripts/dev/vendor_manifest.py metallb             # refresh every file
    uv run python scripts/dev/vendor_manifest.py longhorn longhorn.yaml
    uv run python scripts/dev/vendor_manifest.py --check             # offline, every role

Exit codes: 0 refreshed or every pin holds; 1 a fetch failed, a download contradicted its pin,
or `--check` found a problem; 64 a role or file name with no pin.
"""

import hashlib
import io
import re
import shutil
import sys
import tarfile
from abc import ABC, abstractmethod
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path as _Path
from pathlib import PurePosixPath
from typing import ClassVar


import jinja2

from lib.repo_paths import K8S_ROLES

from lib import yaml_fast
from lib.cli_help import ArgumentParser, error
from lib.exit_codes import FAILED, OK, USAGE_ERROR
from lib.json_types import as_object, JsonObject, as_list, text_or

from validate.asset_pins import Fetcher, fetch

SCHEME = "https://"


@dataclass(frozen=True)
class Vendored(ABC):
    """One pinned upstream download of one role, as its defaults record it."""

    KEY_SUFFIX: ClassVar[str]  # of the defaults key whose list holds the item
    DIRECTORY: ClassVar[str]  # under the role, where the item's `name` lives
    DIGEST_KEY: ClassVar[str]

    role: _Path
    key: str
    name: str
    url: str
    fetched_url: str
    digest: str

    @property
    def path(self) -> _Path:
        return self.role / self.DIRECTORY / self.name

    @abstractmethod
    def held_digest(self) -> str:
        """The digest of what `path` holds."""

    @abstractmethod
    def digest_of(self, body: bytes) -> str:
        """The digest `held_digest` returns once `body` is stored.

        Raises:
            ValueError: `body` is not a download of this kind.
        """

    @abstractmethod
    def store(self, body: bytes) -> list[str]:
        """Write the download `body` to `path`; one report line per thing to act on."""


class Manifest(Vendored):
    """An upstream manifest, kept byte for byte."""

    KEY_SUFFIX = "vendored_manifests"
    DIRECTORY = "files/upstream"
    DIGEST_KEY = "sha256"

    def held_digest(self) -> str:
        return self.digest_of(self.path.read_bytes())

    def digest_of(self, body: bytes) -> str:
        return hashlib.sha256(body).hexdigest()

    def store(self, body: bytes) -> list[str]:
        old = self.path.read_bytes() if self.path.is_file() else b""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_bytes(body)
        return [f"removed upstream: {obj}" for obj in removed_objects(old, body)]


class Plugin(Vendored):
    """A Traefik plugin's source tree, cut from its release archive."""

    KEY_SUFFIX = "vendored_plugins"
    DIRECTORY = "files/plugins"
    DIGEST_KEY = "tree_sha256"

    def held_digest(self) -> str:
        return tree_digest(
            {
                p.relative_to(self.path).as_posix(): p.read_bytes()
                for p in self.path.rglob("*")
                if p.is_file()
            }
        )

    def digest_of(self, body: bytes) -> str:
        return tree_digest(plugin_files(body))

    def store(self, body: bytes) -> list[str]:
        files = plugin_files(body)
        # The whole directory goes, so a file upstream dropped leaves with it.
        if self.path.is_dir():
            shutil.rmtree(self.path)
        for name, data in files.items():
            target = self.path / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        return []


KINDS: tuple[type[Vendored], ...] = (Manifest, Plugin)


def tree_digest(files: Mapping[str, bytes]) -> str:
    """The sha256 of the `sha256sum` listing of `files`, one line per path in byte order."""
    listing = "".join(
        f"{hashlib.sha256(files[name]).hexdigest()}  {name}\n" for name in sorted(files)
    )
    return hashlib.sha256(listing.encode()).hexdigest()


def plugin_files(archive: bytes) -> dict[str, bytes]:
    """The files of a release archive that Traefik interprets, and their licences, by path.

    Traefik reads the root `.traefik.yml` and the Go files. Tests are left out, and so is a
    directory with its own `go.mod`: that is another module, which the plugin cannot import.
    Each path is relative to the archive's one top directory.

    Raises:
        ValueError: The bytes are no gzipped tar, a path climbs out of the tree, or the root
            holds no `.traefik.yml`.
    """
    files: dict[PurePosixPath, bytes] = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
            for member in tar:
                path = PurePosixPath(*PurePosixPath(member.name).parts[1:])
                if ".." in path.parts:
                    raise ValueError(f"the archive holds the path {member.name}")
                content = tar.extractfile(member) if member.isfile() else None
                if content is not None:
                    files[path] = content.read()
    except (tarfile.TarError, EOFError, OSError) as exc:
        raise ValueError(f"not a gzipped tar archive: {exc}") from exc
    manifest, root = PurePosixPath(".traefik.yml"), PurePosixPath(".")
    if manifest not in files:
        raise ValueError("the archive's root holds no .traefik.yml")
    nested = {p.parent for p in files if p.name == "go.mod"} - {root}
    return {
        str(path): data
        for path, data in files.items()
        if nested.isdisjoint(path.parents)
        and (
            path == manifest
            or path.name.startswith("LICENSE")
            or (path.suffix == ".go" and not path.name.endswith("_test.go"))
        )
    }


def _render(template: str, context: JsonObject) -> str:
    env = jinja2.Environment(undefined=jinja2.StrictUndefined, autoescape=False)
    return env.from_string(template).render(context)


def pins_of(role: _Path) -> list[Vendored]:
    """The vendored pins in `role`'s defaults, with `url` rendered from that file alone.

    Raises:
        ValueError: an item lacks `name` or `url`, or its `url` does not render.
    """
    defaults_file = role / "defaults" / "main.yml"
    if not defaults_file.is_file():
        return []
    defaults = as_object(
        yaml_fast.safe_load(defaults_file.read_text()) or {}, str(defaults_file)
    )
    pins = []
    for key, items in defaults.items():
        kind = next((k for k in KINDS if key.endswith(k.KEY_SUFFIX)), None)
        if kind is None:
            continue
        for item in as_list(items or [], key):
            if (
                not isinstance(item, dict)
                or not item.get("name")
                or not item.get("url")
            ):
                raise ValueError(f"{key}: an item lacks `name` or `url`: {item!r}")
            try:
                url = _render(str(item["url"]), defaults)
            except jinja2.TemplateError as exc:
                raise ValueError(
                    f"{key}: {item['name']}: url does not render: {exc}"
                ) from exc
            pins.append(
                kind(
                    role,
                    key,
                    str(item["name"]),
                    url,
                    str(item.get("fetched_url") or ""),
                    str(item.get(kind.DIGEST_KEY) or "").lower(),
                )
            )
    return pins


def check_role(role: _Path) -> list[str]:
    """Every way `role`'s vendored files and their pins disagree, one line each."""
    try:
        pins = pins_of(role)
    except ValueError as exc:
        return [f"{role.name}: {exc}"]
    held = {path for kind in KINDS for path in (role / kind.DIRECTORY).glob("*")}
    problems = [
        f"{role.name}: {path.name} sits in {path.parent.relative_to(role)}/ "
        "with no pin in defaults"
        for path in sorted(held - {pin.path for pin in pins})
    ]
    # A refresh cannot fix a scheme, so these lines carry no "run vendor_manifest.py" hint.
    schemes = [
        f"{role.name}: {pin.name}: url {pin.url} is not an {SCHEME} URL"
        for pin in pins
        if not pin.url.startswith(SCHEME)
    ]
    for pin in pins:
        label = f"{role.name}: {pin.name}"
        if pin.path not in held:
            problems.append(f"{label} is pinned but {pin.DIRECTORY}/ does not hold it")
            continue
        actual = pin.held_digest()
        if actual != pin.digest:
            problems.append(
                f"{label} hashes {actual}, the pin records {pin.digest or 'none'}"
            )
        if pin.url != pin.fetched_url:
            problems.append(
                f"{label}: url renders {pin.url} but the file was fetched from "
                f"{pin.fetched_url or 'nowhere'}"
            )
    return schemes + [
        f"{p}; run scripts/dev/vendor_manifest.py {role.name}" for p in problems
    ]


def roles_in(roles: _Path = K8S_ROLES) -> list[_Path]:
    """Every role directory under `roles`."""
    return sorted(p for p in roles.glob("*") if p.is_dir())


def check_tree(roles: _Path = K8S_ROLES) -> list[str]:
    """`check_role` over every role under `roles`."""
    return [problem for role in roles_in(roles) for problem in check_role(role)]


def _object_keys(text: bytes) -> set[tuple[str, str, str, str]]:
    """(API group, kind, namespace, name) of each document in a manifest stream."""
    keys = set()
    for doc in yaml_fast.safe_load_all(text):
        if not isinstance(doc, dict) or "kind" not in doc:
            continue
        api = str(doc.get("apiVersion", ""))
        meta = as_object(doc.get("metadata") or {}, "metadata")
        group = api.rsplit("/", 1)[0] if "/" in api else ""
        keys.add(
            (
                group,
                text_or(doc["kind"]),
                text_or(meta.get("namespace")),
                text_or(meta.get("name")),
            )
        )
    return keys


def removed_objects(old: bytes, new: bytes) -> list[str]:
    """Each object `old` declares and `new` does not, as `Kind.group namespace/name`."""
    return [
        f"{kind}{'.' + group if group else ''} {namespace + '/' if namespace else ''}{name}"
        for group, kind, namespace, name in sorted(
            _object_keys(old) - _object_keys(new)
        )
    ]


def _rewrite_item(text: str, key: str, name: str, values: dict[str, str]) -> str:
    """Set `values` in `key`'s list item whose first key is `name: <name>`, keeping comments.

    Only the item under the top-level `key` is touched, so another list in the same file
    whose item carries the same name is left alone.
    """
    lines = text.splitlines(keepends=True)
    owner = next(
        (i for i, line in enumerate(lines) if re.match(rf"{re.escape(key)}:", line)),
        None,
    )
    if owner is None:
        raise ValueError(f"no top-level `{key}:` in the defaults")
    end = next(
        (
            i
            for i in range(owner + 1, len(lines))
            # The next top-level key ends the list; a `-` at column 0 is still its item.
            if re.match(r"[^\s#-]", lines[i])
        ),
        len(lines),
    )
    start = next(
        (
            i
            for i in range(owner + 1, end)
            if re.fullmatch(
                rf"\s*- name: [\"']?{re.escape(name)}[\"']?\s*(#.*)?\s*", lines[i]
            )
        ),
        None,
    )
    if start is None:
        raise ValueError(f"no `- name: {name}` item under `{key}:` in the defaults")
    body_indent = lines[start].index("-") + 2
    pending = dict(values)
    for i in range(start + 1, end):
        stripped = lines[i].lstrip(" ")
        if stripped.strip() and len(lines[i]) - len(stripped) < body_indent:
            break
        match = re.match(r"(\s*)(\w+):", lines[i])
        if match and match.group(2) in pending and len(match.group(1)) == body_indent:
            lines[i] = (
                f'{match.group(1)}{match.group(2)}: "{pending.pop(match.group(2))}"\n'
            )
    if pending:
        raise ValueError(f"the `{name}` item has no {', '.join(sorted(pending))} key")
    return "".join(lines)


def refresh(pin: Vendored, fetcher: Fetcher = fetch) -> tuple[bool, list[str]]:
    """Fetch `pin.url`, then write what it serves and its pin; (ok, report lines)."""
    if not pin.url.startswith(SCHEME):
        return False, [
            f"{pin.name}: {pin.url} is not an {SCHEME} URL; nothing was fetched"
        ]
    try:
        status, chunks = fetcher(pin.url)
        body = b"".join(chunks) if status == 200 else b""
    except OSError as exc:
        return False, [f"{pin.name}: fetch failed: {exc}"]
    if status != 200:
        return False, [f"{pin.name}: HTTP {status} from {pin.url}"]
    try:
        actual = pin.digest_of(body)
    except ValueError as exc:
        return False, [f"{pin.name}: {pin.url}: {exc}; nothing was written"]
    if pin.url == pin.fetched_url and actual != pin.digest:
        return False, [
            f"{pin.name}: {pin.url} now hashes {actual}, but the pin for that same URL records "
            f"{pin.digest}. Upstream changed the bytes under a pinned URL; nothing was written"
        ]
    defaults_file = pin.role / "defaults" / "main.yml"
    try:
        # Rewrite the defaults in memory first, so an item the rewrite cannot find leaves
        # both files as they were.
        defaults = _rewrite_item(
            defaults_file.read_text(),
            pin.key,
            pin.name,
            {"fetched_url": pin.url, pin.DIGEST_KEY: actual},
        )
    except ValueError as exc:
        return False, [f"{pin.name}: {exc}; nothing was written"]
    notes = pin.store(body)
    defaults_file.write_text(defaults)
    report = [f"{pin.DIGEST_KEY} {actual} from {pin.url}", *notes]
    return True, [f"{pin.name}: {line}" for line in report]


def _select(role: _Path, names: Iterable[str]) -> list[Vendored] | None:
    pins = pins_of(role)
    wanted = set(names)
    chosen = [pin for pin in pins if not wanted or pin.name in wanted]
    if not chosen or wanted - {pin.name for pin in chosen}:
        return None
    return chosen


def main(
    argv: list[str] | None = None, roles: _Path = K8S_ROLES, fetcher: Fetcher = fetch
) -> int:
    parser = ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("role", nargs="?", help="the role to refresh, such as metallb")
    parser.add_argument(
        "names", nargs="*", help="the pinned names to refresh (default: all)"
    )
    parser.add_argument("--check", action="store_true", help="check every role offline")
    args = parser.parse_args(argv)
    if args.check:
        problems = check_tree(roles)
        for problem in problems:
            print(f"[FAIL] {problem}", file=sys.stderr)
        return FAILED if problems else OK
    if not args.role:
        parser.error("name a role, or pass --check")
    matches = [r for r in roles_in(roles) if r.name == args.role]
    try:
        chosen = _select(matches[0], args.names) if len(matches) == 1 else None
    except ValueError as exc:
        error(f"{args.role}: {exc}")
        return FAILED
    if chosen is None:
        error(f"{args.role} {' '.join(args.names)}: no matching vendored pin".strip())
        return USAGE_ERROR
    ok = True
    for pin in chosen:
        done, report = refresh(pin, fetcher)
        ok &= done
        print("\n".join(report), file=sys.stdout if done else sys.stderr)
    return OK if ok else FAILED


if __name__ == "__main__":
    sys.exit(main())
