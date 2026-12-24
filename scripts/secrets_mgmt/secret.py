#!/usr/bin/env python3
"""secret: one SOPS file per secret, under `secrets/values/`.

A file is encrypted to its readers, to daniel-box and to the off-site recovery key. The readers
come from the tree: the cluster when the cluster render names the secret, and each host whose
package names it. Their keys come from the creation rules in `secrets/.sops.yaml`, so this
module lists no key of its own.

The tree decides the file's format too (`lib.secret_store`). A secret that a role's
`render_sops_manifests` entry names is `<name>.sops.bin`, and any other is `<name>.sops.env`.

Three modes:

  set <name>     — reads the value from stdin, or from a hidden prompt on a terminal, and
                   never from argv. It works out the readers, refuses a value a reader cannot
                   carry, and writes the file. It opens nothing, so it needs no private key.
                   It refuses a name that `secrets.yml` holds. It prints names, never a value.
  check          — needs no key, so CI runs it. Each file holds exactly the one key its name
                   says, as ciphertext, encrypted to exactly its readers, daniel-box and the
                   recovery key.
  move <name>... — OPERATOR-ONLY, because it decrypts, and temporary: it goes when
                   `secrets.yml` is empty. It writes each name's file, decrypts that file
                   again and compares the two values in memory. Only then does it remove the
                   name from `secrets.yml`, the cluster file, `cluster-vars.source` and each
                   host file. Before that it records the date git gives the value's last
                   change in `secrets/secret_rotation.yml`. A renamed value has no such date
                   and keeps the registry's. A failure leaves every file as it was. It prints
                   names and readers only.

A `.sops.bin` file carries any text but an empty one. A `.sops.env` value may span lines when
only hosts read it: the dotenv holds each line break as `\\n`, and `homelab-secrets` gets the
line breaks back from sops. The cluster's substitution refuses such a value.

From stdin, a value of one line loses its line ending. A value of several lines keeps its last
one, which a PEM key needs.

Exit codes: 0 done or clean; 1 refused, failed, or a problem found; 64 a usage error.

Run: echo -n "$TOKEN" | uv run python scripts/secrets_mgmt/secret.py set my_token
     uv run python scripts/secrets_mgmt/secret.py check
     uv run python scripts/secrets_mgmt/secret.py move homepage_ha_token   # operator-only
"""

import contextlib
import getpass
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from lib import secret_store
from lib.cli_help import ArgumentParser
from lib.exit_codes import FAILED, OK
from lib.repo_paths import REPO
from secrets_mgmt.cluster_vars import (
    Run,
    SopsFailed,
    decrypt,
    fleet_expected,
    placement_problems,
    url_problems,
    value_refusals,
)
from secrets_mgmt.cluster_vars_check import (
    Expected,
    Tree,
    ciphertext_problems,
    dotenv_names,
    file_recipients,
    rule_recipients,
)
from secrets_mgmt.consumers import tree_hosts, tree_keys
from secrets_mgmt.git_dates import (
    advance_last_rotated,
    ciphertext_rotation_dates,
    is_shallow,
)
from secrets_mgmt.host_secrets import host_files
from secrets_mgmt.rotation_tools import RotationTools

Render = Callable[[], Expected]

_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# The renderer names an unknown secret in three shapes: Jinja's strict undefined, a
# builder's `ctx[name]`, and `render_secrets`.
_MISSING = re.compile(
    r"'(\w+)' is undefined|KeyError: '(\w+)'"
    r"|maps fields to \[([^\]]*)\], which are not SOPS keys"
)
_REGISTRY = "secret_rotation.yml"


class Refused(Exception):
    """`set` or `move` will not carry on. The message names secrets, never a value."""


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


def readers(tree: Tree, name: str, expected: Expected) -> Readers:
    """Who reads `name`, from the cluster render and each host's tree."""
    return Readers(
        name in expected.keys | expected.whole,
        tuple(
            host for host in tree_hosts(tree.root) if name in tree_keys(tree.root, host)
        ),
    )


def recipients(tree: Tree, found: Readers) -> set[str]:
    """The age keys a secret with readers `found` is encrypted to.

    They are the keys of the generic rule, which are daniel-box's and recovery's, plus those
    of the cluster file's rule and of each reading host's rule.

    Raises:
        Refused: `secrets/.sops.yaml` has no rule for one of them.
    """
    config = tree.sops_config.read_text()
    paths = [secret_store.STORE_NAME]
    if found.cluster:
        paths.append(tree.cluster_file.relative_to(tree.secrets_dir).as_posix())
    paths += [f"hosts/{host}.sops.yaml" for host in found.hosts]
    keys: set[str] = set()
    for path in paths:
        rule = rule_recipients(config, path)
        if rule is None:
            raise Refused(f"secrets/.sops.yaml has no creation rule for {path}")
        keys |= rule
    return keys


def is_whole(name: str, found: Readers, expected: Expected) -> bool:
    """Whether `name`, which `found` reads, takes the binary format.

    Raises:
        Refused: A placeholder or a host names it as well, and neither reads that format.
    """
    if name not in expected.whole:
        return False
    others = ["a placeholder"] * (name in expected.keys) + list(found.hosts)
    if others:
        raise Refused(
            f"{name}: a `render_sops_manifests` entry names it, and so does "
            f"{', '.join(others)}, which cannot read a {secret_store.WHOLE_SUFFIX} file"
        )
    return True


def transport_refusals(name: str, value: str, whole: bool) -> list[str]:
    """Why the file of `name` cannot carry `value` to any reader, naming the secret alone."""
    if not value:
        return [f"{name}: empty, and SOPS leaves an empty value unencrypted"]
    if whole:
        return []
    if "\r" in value:
        return [f"{name}: holds a carriage return"]
    if "\\n" in value:
        return [
            f"{name}: holds a backslash followed by `n`, which SOPS reads back from a "
            "dotenv as a line break"
        ]
    return []


def _cluster_refusals(name: str, value: str, expected: Expected) -> list[str]:
    """What `cluster_vars.py write` would refuse about a new value of `name`."""
    one = replace(expected, keys=expected.keys & {name})
    values = {name: value}
    placed = placement_problems(values, one) + url_problems(values, one)
    return value_refusals(values, one) + [line for _, line in placed]


def _missing_names(message: str) -> list[str]:
    """The secrets a render failure says are unknown; none for any other failure."""
    found = _MISSING.search(message)
    held = next((group for group in found.groups() if group), "") if found else ""
    return re.findall(r"\w+", held)


def _render(tree: Tree, expected: Render, *, stand_in: bool = True) -> Expected:
    """`expected()`, with a stand-in for each other secret a template names and none holds.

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
                return expected()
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
        SopsFailed: sops exited non-zero, timed out or did not start.
    """
    kind = "binary" if whole else "dotenv"
    line = value.replace("\n", "\\n")
    # A scratch directory with no .sops.yaml above it, so `--age` alone chooses the keys.
    with tempfile.TemporaryDirectory() as scratch:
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
                cwd=scratch,
            ).stdout
        except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
            raise SopsFailed(f"sops encrypt failed for {name}") from e


def _unset(path: Path, name: str, run: Run) -> None:
    """Drop `name` from the SOPS file `path`, leaving every other ciphertext as it was."""
    try:
        run(
            ["sops", "unset", str(path), json.dumps([name])],
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        )
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
        raise SopsFailed(f"sops unset failed on {path.name}") from e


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


def _write(
    tree: Tree, name: str, value: str, whole: bool, keys: set[str], run: Run
) -> Path:
    """Write `name`'s one file, in the format `whole` says, and return its path."""
    paths = _paths(tree, name)
    _replace(paths[whole], encrypt_value(name, value, whole, keys, run))
    paths[not whole].unlink(missing_ok=True)
    return paths[whole]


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


def _stored(tree: Tree) -> dict[str, str]:
    """The names `secrets.yml` holds, mapped to their ciphertext."""
    if not tree.secrets.is_file():
        return {}
    return secret_store.parse(tree.secrets.read_text())


def set_value(
    tree: Tree, name: str, value: str, expected: Render, run: Run = subprocess.run
) -> Readers:
    """Write `value` as `name`'s own file, and return its readers. Needs no private key.

    Raises:
        Refused: The name or the value cannot be written; the file is as it was.
        SopsFailed: sops could not encrypt; the file is as it was.
    """
    if not _NAME.fullmatch(name) or name.startswith("sops_"):
        raise Refused(f"{name!r} is not a secret's name")
    if name in _stored(tree):
        raise Refused(
            f"{name}: secrets.yml holds it. Change it there, or have the operator move it "
            f"out first with `secret.py move {name}`"
        )
    path = secret_store.value_file(name, tree.secrets_dir)
    with _restoring(_paths(tree, name).values()):
        # The render takes the secrets' names from their files, so a new name needs a file
        # before the render can say who reads it.
        if not path.is_file():
            _replace(path, f"{name}=\n")
        rendered = _render(tree, expected)
        found = readers(tree, name, rendered)
        whole = is_whole(name, found, rendered)
        refusals = transport_refusals(name, value, whole)
        if found.cluster and not whole:
            refusals += _cluster_refusals(name, value, rendered)
        if refusals:
            raise Refused("\n".join(refusals))
        _write(tree, name, value, whole, recipients(tree, found), run)
    return found


def _file_problems(tree: Tree, path: Path) -> list[str]:
    """What is wrong with one file under `secrets/values/`, short of who it is encrypted to."""
    label = tree.rel(path)
    name = secret_store.name_of(path.name) or ""
    if not _NAME.fullmatch(name):
        return [
            f"{label} is not named <name>{secret_store.SUFFIX} or "
            f"<name>{secret_store.WHOLE_SUFFIX}"
        ]
    try:
        text = secret_store.dotenv_form(path.read_text(), path.name)
    except ValueError:
        return [f"{label} is not a JSON object"]
    problems = ciphertext_problems(label, text, dotenv=True)
    if (held := dotenv_names(text)) != {name}:
        listed = ", ".join(sorted(held)) or "no key"
        problems.append(f"{label} holds {listed}, not exactly `{name}`")
    return problems


def check(tree: Tree, expected: Render) -> list[str]:
    """Every way the files under `secrets/values/` are wrong; empty when clean.

    It renders the cluster only when there is a file to judge.
    """
    directory = tree.secrets_dir / secret_store.VALUES_NAME
    files = sorted(directory.iterdir()) if directory.is_dir() else []
    problems = [line for path in files for line in _file_problems(tree, path)]
    problems += [
        f"{name}: in secrets.yml and in {secret_store.VALUES_PATH}; a secret lives in one "
        "place"
        for name in sorted(
            secret_store.value_names(tree.secrets_dir) & _stored(tree).keys()
        )
    ]
    if problems or not files:
        return problems
    try:
        rendered = _render(tree, expected, stand_in=False)
    except Refused as exc:
        return [f"{exc}, so no reader is known"]
    for path in files:
        name = secret_store.name_of(path.name) or ""
        try:
            found = readers(tree, name, rendered)
            right = _paths(tree, name)[is_whole(name, found, rendered)]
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
        text = secret_store.dotenv_form(path.read_text(), path.name)
        have = file_recipients(text, dotenv=True)
        if have != want:
            problems.append(
                f"{tree.rel(path)}: its readers are {found}, so it takes {len(want)} "
                f"key(s): {len(want - have)} missing and {len(have - want)} not a reader's. "
                f"`secret.py set {name}` rewrites it"
            )
    return problems


def move(
    tree: Tree,
    names: Sequence[str],
    expected: Render,
    tools: RotationTools,
    run: Run = subprocess.run,
) -> dict[str, Readers]:
    """Move `names` out of `secrets.yml` into their own files; return each one's readers.

    Operator-only, because it decrypts. No plaintext reaches an argv, a file or a message.

    Raises:
        Refused: A name cannot move, or a new file did not read back the same.
        SopsFailed: A sops call failed.
        Every file is as it was after either.
    """
    names = sorted(set(names))
    if absent := [name for name in names if name not in _stored(tree)]:
        raise Refused(f"secrets.yml holds no {', '.join(absent)}")
    if own := sorted(secret_store.value_names(tree.secrets_dir) & set(names)):
        raise Refused(
            f"{', '.join(own)}: already under {secret_store.VALUES_PATH} as well"
        )
    if is_shallow(tools):
        raise Refused("the clone is shallow, so git cannot date a value's last change")
    registry_path = tree.secrets_dir / _REGISTRY
    registry = tools.load_registry(registry_path)
    if unlisted := [name for name in names if name not in registry.entries]:
        raise Refused(
            f"{', '.join(unlisted)}: no row in {_REGISTRY} (`secret_rotation.py sync`)"
        )
    dates = ciphertext_rotation_dates(tools)
    rendered = _render(tree, expected)
    found = {name: readers(tree, name, rendered) for name in names}
    whole = {name: is_whole(name, found[name], rendered) for name in names}

    values = decrypt(tree, tree.secrets, run)
    plain, refusals = {}, []
    for name in names:
        value = values[name]
        if isinstance(value, bool) or not isinstance(value, str | int):
            refusals.append(f"{name}: not a string or a whole number")
            continue
        plain[name] = str(value)
        refusals += transport_refusals(name, plain[name], whole[name])
    if refusals:
        raise Refused("\n".join(refusals))

    hosts = list(host_files(tree.root).values())
    touched = [
        tree.secrets,
        tree.cluster_file,
        tree.source,
        registry_path,
        *hosts,
        *(path for name in names for path in _paths(tree, name).values()),
    ]
    with _restoring(touched):
        for name in names:
            keys = recipients(tree, found[name])
            path = _write(tree, name, plain[name], whole[name], keys, run)
            key = "data" if whole[name] else name
            if decrypt(tree, path, run) != {key: plain[name]}:
                raise Refused(f"{name}: the new file does not read back the same")
        if advance_last_rotated(registry, {n: dates[n] for n in names if n in dates}):
            tools.save_registry(registry, str(registry_path))
        _remove_copies(tree, names, hosts, run)
    return found


def _remove_copies(
    tree: Tree, names: Sequence[str], hosts: Sequence[Path], run: Run
) -> None:
    """Drop `names` from `secrets.yml`, the cluster file, its `.source` and each host file.

    A host file left with no key is deleted. The cluster file stays, because the bundle
    always carries it.
    """
    for name in names:
        _unset(tree.secrets, name, run)
    if tree.cluster_file.is_file():
        for name in sorted(dotenv_names(tree.cluster_file.read_text()) & set(names)):
            _unset(tree.cluster_file, name, run)
    if tree.source.is_file():
        lines = tree.source.read_text().splitlines(keepends=True)
        tree.source.write_text(
            "".join(line for line in lines if line.partition(" ")[0] not in names)
        )
    for path in hosts:
        held = secret_store.parse(path.read_text(), path.name).keys()
        gone = sorted(held & set(names))
        if gone and len(gone) == len(held):
            path.unlink()
            continue
        for name in gone:
            _unset(path, name, run)


def _read_value() -> str:
    """The value from a hidden prompt on a terminal, else from stdin.

    A value of one line loses its line ending; a value of several lines keeps its last one.
    """
    if sys.stdin.isatty():
        return getpass.getpass("value (hidden): ")
    given = sys.stdin.read()
    line = given.removesuffix("\n").removesuffix("\r")
    return given if "\n" in line else line


def main(
    argv: list[str] | None = None,
    tree: Tree | None = None,
    expected: Render = fleet_expected,
    tools: RotationTools | None = None,
    run: Run = subprocess.run,
) -> int:
    """Parse `argv`, run the mode, and return its exit code."""
    parser = ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    sub = parser.add_subparsers(dest="mode", required=True)
    one = sub.add_parser("set", help="write one secret's file, from stdin or a prompt")
    one.add_argument("name", help="the secret's name; never its value")
    sub.add_parser("check", help="assert the files without decrypting")
    many = sub.add_parser("move", help="operator-only: move out of secrets.yml")
    many.add_argument("names", nargs="+", metavar="name")
    args = parser.parse_args(argv)
    tree = tree or Tree(REPO)
    if args.mode == "check":
        if problems := check(tree, expected):
            print("\n".join(problems), file=sys.stderr)
            return FAILED
        print("secret check: clean")
        return OK
    tools = tools or RotationTools()
    try:
        if args.mode == "set":
            written = {
                args.name: set_value(tree, args.name, _read_value(), expected, run)
            }
        else:
            written = move(tree, args.names, expected, tools, run)
    except (Refused, SopsFailed) as exc:
        print(f"secret {args.mode}: {exc}\nNothing was changed.", file=sys.stderr)
        return FAILED
    except (ValueError, subprocess.CalledProcessError, OSError) as exc:
        # A ValueError could quote decrypted text, so only the type is printed.
        print(
            f"secret {args.mode}: {type(exc).__name__}. Nothing was changed.",
            file=sys.stderr,
        )
        return FAILED
    for name, found in written.items():
        path = secret_store.value_file(name, tree.secrets_dir)
        done = (
            f"written to {tree.rel(path)}"
            if args.mode == "set"
            else "moved, reads back the same"
        )
        print(f"{name}   {done}   readers: {found}")
    if args.mode == "set":
        registry = tools.load_registry(tree.secrets_dir / _REGISTRY)
        if args.name not in registry.entries:
            print(
                "register it for rotation: uv run python "
                "scripts/secrets_mgmt/secret_rotation.py sync"
            )
    return OK


if __name__ == "__main__":
    sys.exit(main())
