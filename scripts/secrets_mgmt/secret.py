#!/usr/bin/env python3
"""secret: one SOPS file per secret, under `secrets/values/`.

A file is encrypted to its readers, to daniel-box and to the off-site recovery key. The readers
come from the tree: the cluster when the cluster render names the secret, and each host whose
package names it. Their keys come from the map in `secrets/.sops.yaml`, so this
module lists no key of its own.

The tree decides the file's format too (`lib.secret_store`). A secret that a role's
`render_sops_manifests` entry names is `<name>.sops.bin`, and any other is `<name>.sops.env`.

Two modes:

  set <name>        — reads the value from stdin, or from a hidden prompt on a terminal, and
                      never from argv. It works out the readers, refuses a value a reader
                      cannot carry (`value_rules`), writes the file, and records the date in
                      the rotation registry (`secret_registry.record_set`). It opens nothing,
                      so it needs no private key. It prints names, never a value.
  check [FILE ...]  — needs no key, so CI runs it. Each file holds exactly the one key its name
                      says, as ciphertext, encrypted to exactly its readers, daniel-box and the
                      recovery key, and `secrets/` holds no other store. Given files, it
                      asserts only that each one holds ciphertext, which is what `promote`
                      asks of a bundle's copies.

A `.sops.bin` file carries any text but an empty one. A `.sops.env` value may span lines when
only hosts read it: the dotenv holds each line break as `\\n`, and `homelab-secrets` gets the
line breaks back from sops. The cluster's substitution refuses such a value.

From stdin, a value of one line loses its line ending. A value of several lines keeps its last
one, which a PEM key needs.

Exit codes: 0 done or clean; 1 refused, failed, or a problem found; 64 a usage error.

Run: echo -n "$TOKEN" | uv run python scripts/secrets_mgmt/secret.py set my_token
     uv run python scripts/secrets_mgmt/secret.py check
"""

import contextlib
import datetime as dt
import getpass
import os
import re
import subprocess
import sys
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

from lib import secret_store, yaml_fast
from lib.cli_help import ArgumentParser
from lib.exit_codes import FAILED, OK
from lib.json_types import as_object, text_or
from lib.repo_paths import REPO
from secrets_mgmt.cluster_use import ClusterUse, cluster_use
from secrets_mgmt.consumers import tree_hosts, tree_keys
from secrets_mgmt.rotation_tools import load_registry, save_registry, today
from secrets_mgmt.sealed_file import (
    ciphertext_problems,
    dotenv_names,
    file_recipients,
)
from secrets_mgmt.secrets_lib.registry_model import RegistryError
from secrets_mgmt.secrets_lib.secret_registry import record_set
from secrets_mgmt.value_rules import refusals

Render = Callable[[], ClusterUse]
Run = Callable[..., subprocess.CompletedProcess]
Clock = Callable[[], dt.date]

_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# What Linux keeps of one line typed or pasted at a prompt; the rest is dropped.
TERMINAL_LINE_BYTES = 4095
# What `secrets/` holds beside the secrets: no value, only public keys and dates.
_REGISTERS = frozenset({".sops.yaml", "recovery_kit.yml", "secret_rotation.yml"})
# The renderer names an unknown secret in three shapes: Jinja's strict undefined, a
# builder's `ctx[name]`, and `render_secrets`.
_MISSING = re.compile(
    r"'(\w+)' is undefined|KeyError: '(\w+)'"
    r"|maps fields to \[([^\]]*)\], which are not SOPS keys"
)


class Refused(Exception):
    """`set` wrote nothing, or `check` cannot judge. The message names secrets, never a value."""


@dataclass(frozen=True)
class Tree:
    """The paths this tool reads and writes, under one root; a test passes a fixture tree."""

    root: Path

    @property
    def secrets_dir(self) -> Path:
        return self.root / "secrets"

    @property
    def sops_config(self) -> Path:
        return self.secrets_dir / ".sops.yaml"

    @property
    def registry(self) -> Path:
        return self.secrets_dir / "secret_rotation.yml"

    def rel(self, path: Path) -> str:
        """`path` relative to the root, as git names it."""
        return path.relative_to(self.root).as_posix()


@dataclass(frozen=True)
class Readers:
    """The machines that read one secret, besides daniel-box's operator key.

    Attributes:
        cluster: Whether the cluster render names it.
        hosts: Each host whose package names it, sorted.
    """

    cluster: bool = False
    hosts: tuple[str, ...] = ()

    def __str__(self) -> str:
        named = ["cluster"] * self.cluster + list(self.hosts)
        return ", ".join(named) or "none (daniel-box and the recovery key only)"


def readers(tree: Tree, name: str, use: ClusterUse) -> Readers:
    """Who reads `name`, from the cluster render and each host's tree."""
    return Readers(
        name in use.keys | use.whole,
        tuple(
            host for host in tree_hosts(tree.root) if name in tree_keys(tree.root, host)
        ),
    )


def recipients(tree: Tree, found: Readers) -> set[str]:
    """The age keys a secret with readers `found` is encrypted to, from `secrets/.sops.yaml`.

    They are the recovery key, daniel-box's and each reader's. A machine lists two keys,
    comma-separated, while one replaces the other.

    Raises:
        Refused: The file names no key for one of them.
    """
    config = as_object(yaml_fast.safe_load(tree.sops_config.read_text()), "sops config")
    listed = as_object(config.get("keys") or {}, "keys")
    machines = {"recovery", "daniel-box", *found.hosts}
    if found.cluster:
        machines.add("cluster")
    keys = {name: text_or(listed.get(name)) for name in machines}
    if missing := sorted(name for name, key in keys.items() if not key):
        raise Refused(f"secrets/.sops.yaml names no key for {', '.join(missing)}")
    return {key.strip() for held in keys.values() for key in held.split(",")}


def is_whole(name: str, found: Readers, use: ClusterUse) -> bool:
    """Whether `name`, which `found` reads, takes the binary format.

    Raises:
        Refused: A placeholder or a host names it as well, and neither reads that format.
    """
    if name not in use.whole:
        return False
    others = ["a placeholder"] * (name in use.keys) + list(found.hosts)
    if others:
        raise Refused(
            f"{name}: a `render_sops_manifests` entry names it, and so does "
            f"{', '.join(others)}, which cannot read a {secret_store.WHOLE_SUFFIX} file"
        )
    return True


def _missing_names(message: str) -> list[str]:
    """The secrets a render failure says are unknown; none for any other failure."""
    found = _MISSING.search(message)
    held = next((group for group in found.groups() if group), "") if found else ""
    return re.findall(r"\w+", held)


def _render(tree: Tree, render: Render, *, stand_in: bool = True) -> ClusterUse:
    """`render()`, with a stand-in for each other secret a template names and none holds.

    A role that adds two secrets names both before either is set, and the strict render fails
    on whichever is still missing. Without `stand_in` nothing is written, and that name fails
    the render like any other error.

    Raises:
        Refused: The render fails for any other reason.
    """
    from renderer.renderer_lib.cluster import RenderRefused
    from renderer.renderer_lib.environment import RenderError

    stand_ins: list[Path] = []
    try:
        while True:
            try:
                return render()
            except (RenderError, RenderRefused, ValueError) as exc:
                missing = {
                    name: secret_store.value_file(name, tree.secrets_dir)
                    for name in (_missing_names(str(exc)) if stand_in else [])
                }
                if not missing or any(path.exists() for path in missing.values()):
                    raise Refused(f"the cluster render failed: {exc}") from exc
                for name, path in missing.items():
                    _replace(path, f"{name}=\n")
                    stand_ins.append(path)
                    print(
                        f"the render also names {name}, which no secret holds yet",
                        file=sys.stderr,
                    )
    finally:
        for path in stand_ins:
            path.unlink()


def encrypt_value(name: str, value: str, whole: bool, keys: set[str], run: Run) -> str:
    """The file SOPS writes for `name` holding `value`, encrypted to `keys`, from stdin.

    Raises:
        Refused: sops exited non-zero, timed out or did not start.
    """
    kind = "binary" if whole else "dotenv"
    line = value.replace("\n", "\\n")
    try:
        return run(
            [
                "sops",
                "encrypt",
                "--age",
                ",".join(sorted(keys)),
                "--input-type",
                kind,
                "--output-type",
                kind,
                "/dev/stdin",
            ],
            input=value if whole else f"{name}={line}\n",
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        ).stdout
    except OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired:
        # The failure's own text can hold plaintext, so the chain is cut here.
        raise Refused(f"sops encrypt failed for {name}") from None


def _replace(path: Path, text: str) -> None:
    """Write `text` as `path`, through a temporary file and a rename."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text)
    os.replace(temporary, path)


def _paths(tree: Tree, name: str) -> dict[bool, Path]:
    """`name`'s path in each format, the binary one under True."""
    whole = secret_store.whole_file(name, tree.secrets_dir)
    return {True: whole, False: whole.with_name(f"{name}{secret_store.SUFFIX}")}


@contextlib.contextmanager
def _restoring(paths: Iterable[Path]) -> Iterator[None]:
    """Put every one of `paths` back as it was, or absent, if the block raises."""
    before = {path: path.read_bytes() if path.is_file() else None for path in paths}
    try:
        yield
    except BaseException:
        for path, content in before.items():
            if content is None:
                path.unlink(missing_ok=True)
            else:
                path.write_bytes(content)
        raise


def _held_keys(path: Path) -> set[str]:
    """The age keys the file at `path` is encrypted to; none for a file that does not read."""
    try:
        return file_recipients(secret_store.dotenv_form(path.read_text(), path.name))
    except ValueError:
        return set()


def set_value(
    tree: Tree,
    name: str,
    value: str,
    render: Render,
    run: Run = subprocess.run,
    clock: Clock = today,
) -> tuple[Readers, str]:
    """Write `value` as `name`'s own file and record it for rotation. Needs no private key.

    Returns:
        The secret's readers, and `record_set`'s line about its rotation date.

    Raises:
        Refused: The name or the value cannot be written.
        RegistryError: The rotation registry is malformed.

        Either leaves the file and the registry as they were.
    """
    if not _NAME.fullmatch(name) or name.startswith("sops_"):
        raise Refused(f"{name!r} is not a secret's name")
    paths = _paths(tree, name)
    with _restoring([*paths.values(), tree.registry]):
        existed = {path for path in paths.values() if path.is_file()}
        # The render takes the secrets' names from their files, so a new name needs a file
        # before the render can say who reads it.
        if not existed:
            _replace(paths[False], f"{name}=\n")
        use = _render(tree, render)
        found = readers(tree, name, use)
        whole = is_whole(name, found, use)
        if refused := refusals(name, value, whole, use):
            raise Refused("\n".join(refused))
        keys = recipients(tree, found)
        rewritten = paths[whole] in existed and _held_keys(paths[whole]) == keys
        _replace(paths[whole], encrypt_value(name, value, whole, keys, run))
        paths[not whole].unlink(missing_ok=True)
        registry = load_registry(tree.registry)
        note = record_set(registry, name, clock(), rewritten)
        save_registry(registry, tree.registry)
    return found, note


def _sealed_problems(label: str, path: Path) -> tuple[str, list[str]]:
    """The file's dotenv form, and why `path` is not a sealed file."""
    try:
        text = secret_store.dotenv_form(path.read_text(), path.name)
    except ValueError:
        return "", [f"{label} is not a JSON object"]
    return text, ciphertext_problems(label, text)


def _file_problems(tree: Tree, path: Path) -> list[str]:
    """What is wrong with one file under `secrets/values/`, short of who it is encrypted to."""
    label = tree.rel(path)
    name = secret_store.name_of(path.name) or ""
    if not _NAME.fullmatch(name):
        return [
            f"{label} is not named <name>{secret_store.SUFFIX} or "
            f"<name>{secret_store.WHOLE_SUFFIX}"
        ]
    text, problems = _sealed_problems(label, path)
    if text and (held := dotenv_names(text)) != {name}:
        listed = ", ".join(sorted(held)) or "no key"
        problems.append(f"{label} holds {listed}, not exactly `{name}`")
    return problems


def check(tree: Tree, render: Render) -> list[str]:
    """Every way the files under `secrets/values/` are wrong; empty when clean."""
    directory = tree.secrets_dir / secret_store.VALUES_NAME
    files = sorted(directory.iterdir()) if directory.is_dir() else []
    problems = [line for path in files for line in _file_problems(tree, path)]
    problems += [
        f"{tree.rel(path)} is a second store: a secret goes under {tree.rel(directory)}"
        for path in sorted(tree.secrets_dir.iterdir())
        if path != directory and path.name not in _REGISTERS
    ]
    if problems:
        return problems
    if not files:
        return [f"{tree.rel(directory)} holds no secret"]
    try:
        use = _render(tree, render, stand_in=False)
    except Refused as exc:
        return [f"{exc}, so no reader is known"]
    for path in files:
        name = secret_store.name_of(path.name) or ""
        try:
            found = readers(tree, name, use)
            right = _paths(tree, name)[is_whole(name, found, use)]
            want = recipients(tree, found)
        except Refused as exc:
            problems.append(str(exc))
            continue
        if path != right:
            problems.append(
                f"{tree.rel(path)}: the tree reads it as {right.name}. "
                f"`secret.py set {name}` rewrites it"
            )
            continue
        have = _held_keys(path)
        if have != want:
            problems.append(
                f"{tree.rel(path)}: its readers are {found}, so it takes {len(want)} "
                f"key(s): {len(want - have)} missing and {len(have - want)} not a reader's. "
                f"`secret.py set {name}` rewrites it"
            )
    return problems


def _read_value() -> str:
    """The value from a hidden prompt on a terminal, else from stdin.

    A value of one line loses its line ending; a value of several lines keeps its last one.

    Raises:
        Refused: The prompt returned as many bytes as a terminal line can hold, so the terminal
            may have cut the paste.
    """
    if sys.stdin.isatty():
        typed = getpass.getpass("value (hidden): ")
        if len(typed.encode()) >= TERMINAL_LINE_BYTES:
            raise Refused(
                "the terminal keeps no more of one line; send the value from its file with "
                "`< <file>`"
            )
        return typed
    given = sys.stdin.read()
    line = given.removesuffix("\n").removesuffix("\r")
    return given if "\n" in line else line


def main(
    argv: list[str] | None = None,
    tree: Tree | None = None,
    render: Render = cluster_use,
    run: Run = subprocess.run,
    clock: Clock = today,
) -> int:
    """Parse `argv`, run the mode, and return its exit code."""
    parser = ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    sub = parser.add_subparsers(dest="mode", required=True)
    one = sub.add_parser("set", help="write one secret's file, from stdin or a prompt")
    one.add_argument("name", help="the secret's name; never its value")
    judge = sub.add_parser("check", help="assert the files without decrypting")
    judge.add_argument(
        "files",
        nargs="*",
        type=Path,
        metavar="FILE",
        help="assert only that each of these holds ciphertext; never a directory",
    )
    args = parser.parse_args(argv)
    tree = tree or Tree(REPO)
    if args.mode == "check":
        if directories := [str(path) for path in args.files if path.is_dir()]:
            parser.error(f"check takes files, not the directories {directories}")
        problems = [
            line for path in args.files for line in _sealed_problems(str(path), path)[1]
        ]
        if not args.files:
            problems = check(tree, render)
        if problems:
            print("\n".join(problems), file=sys.stderr)
            return FAILED
        print("secret check: clean")
        return OK
    try:
        found, note = set_value(tree, args.name, _read_value(), render, run, clock)
    except (Refused, OSError, RegistryError) as exc:
        print(f"secret set: {exc}\nNothing was changed.", file=sys.stderr)
        return FAILED
    path = tree.rel(secret_store.value_file(args.name, tree.secrets_dir))
    print(f"{args.name}   written to {path}   readers: {found}")
    if note:
        print(f"{args.name}   {note}")
    return OK


if __name__ == "__main__":
    sys.exit(main())
