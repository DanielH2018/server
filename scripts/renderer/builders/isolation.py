"""A role's builder, run in processes of its own that read no secret value (ADR-0046).

A builder is code the render runs, and a patch it makes to its process holds for every line
that process runs after it. `run_builder` forks a child for each build. The child loads the
builder, calls its entry with the context, and writes the documents back through a pipe as
JSON, then exits. The parent reads that JSON, checks its shape and returns it. So the
process that serializes every role runs no builder code, and no patch one builder makes
reaches another role, `role.texts` or the YAML writer.

The child writes the documents through `secret.plain`, which takes only exact dicts, lists,
text, numbers, booleans and `SecretRef`s, so no object of a builder's own class decides how
its documents are encoded.

A builder is handed a token for each secret, never its value, so what it ships can depend
on a secret only through a token. `run_builder` builds the role twice, in two children.
Build A gives each secret a token of lowercase letters, and build B gives each a token of 70
characters that holds a double quote, a backslash, a single quote and a space
(`secret_tokens.py`). The parent puts each secret's value back in place of each whole token
in both results and refuses the role if the two differ. A builder that reversed, cased,
padded, sliced, measured, hashed or escaped a secret wrote text that depends on the token,
so its two results differ. The check reads what the builder shipped, so it holds for a
patch to Jinja, to the YAML writer or to `copy`, whichever route reaches it. It also holds
for a function of the builder library, through each role that calls it.

What the check guarantees: in what ships, each secret appears whole or not at all, and
nothing else in the output depends on a secret's value or length. It is the only check on a
builder, and four things stay unchecked:

- A secret replaced by a constant ships the constant.
- Code no render reaches ships nothing.
- A child inherits the parent's memory, so a builder that walks the stack or the heap to the
  parent's `ctx` reads what the parent holds there. The cluster render holds a sentinel or a
  stub in it and never a real secret, so that route reads a constant, as the first one does.
- A tiny answer derived from a token, such as one bit of its hash or which of two secrets
  sorts first, can be the same in both builds, and the check passes it then.

Typical usage example:

    shipped = run_builder(role_dir, ctx, keys, "manifests")
    shipped.built      # each secret as its value
    shipped.digested   # each secret as Flux's `${key}`
"""

import ast
import importlib.abc
import json
import os
import sys
import warnings
from collections.abc import Callable, Collection, Mapping, Sequence
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import CodeType, ModuleType
from typing import Any, NamedTuple, NoReturn, cast, override

from lib.repo_paths import BUILDER_FILE, BUILDER_LIB, builder_files
from renderer.builders.secret import plain, wrap
from renderer.builders.secret_tokens import (
    TOKENS_A,
    TOKENS_B,
    Swap,
    first_difference,
    replaced,
)

type Manifest = dict[str, Any]
type Built = dict[str, list[Manifest]]
type Sources = Mapping[str, ast.Module]

# The package each role's builder runs in, as `<PACKAGE>.<role>.builder`.
PACKAGE = "k8s_role_builder"
# The functions a render calls from outside the builder. Readers such as
# `lib.repo_paths.builder_defines` look for them in `builder.py` alone.
ENTRIES = frozenset({"manifests", "verify", "precheck"})


class BuilderError(Exception):
    """A builder failed in its own process; the message reads `<type>: <what it raised>`."""


class Shipped(NamedTuple):
    """What a role's builder ships, in the two forms a render reads.

    Attributes:
        built: Each file's documents, with each secret as its value.
        digested: The same documents with each secret as Flux's `${key}`.
    """

    built: Built
    digested: Built


def run_builder(
    role_dir: Path,
    ctx: Mapping[str, Any],
    keys: Collection[str],
    entry: str,
) -> Shipped:
    """Each file the builder's `entry` writes for `ctx`, built twice in child processes.

    No builder reads a value of `ctx[key]` for a key in `keys`. It reads a token, and the
    parent puts the value in place of each whole token after both builds return. The
    builder's files are `lib.repo_paths.builder_files`, each compiled from its parsed tree,
    so a render reads and writes no bytecode cache in the role.

    Args:
        role_dir: The role's directory, which holds the builder.
        ctx: The role's render context.
        keys: The secret keys, whose string values the builder reads as `SecretRef`s that
            hold a token.
        entry: The builder function to call: `manifests`, `verify` or `precheck`.

    Returns:
        Each file's documents with each secret as its value, and again with each as
        Flux's `${key}`.

    Raises:
        SyntaxError: A file of the builder does not parse.
        ValueError: A part under `builder_lib/` defines an entry function.
        BuilderError: The builder raised, defines no `entry`, writes a file with no
            document, returns a value no JSON holds, its process replied with nothing a
            file map reads as, or the two builds ship different text. The message of the
            last names the file and the path of the first difference, never a value.
    """
    sources = _parse(role_dir)
    names = sorted(key for key in keys if isinstance(ctx.get(key), str))
    builds = []
    for kind in (TOKENS_A, TOKENS_B):
        tokens = kind.tokens(names)
        child = _fork({**ctx, **tokens}, role_dir, sources, keys, entry)
        builds.append((kind, tokens, child))
    got_a, got_b = [_collect(*child) for _, _, child in builds]
    values = {name: cast(str, ctx[name]) for name in names}
    marks = {name: "${" + name + "}" for name in names}
    (value_a, mark_a), (value_b, mark_b) = [
        (kind.swapper(tokens, values), kind.swapper(tokens, marks))
        for kind, tokens, _ in builds
    ]
    if isinstance(got_a, BuilderError) or isinstance(got_b, BuilderError):
        raise _failed(got_a, got_b, mark_a, mark_b)
    # DECIDED: the rendered result is checked, not the builder's source. The operator ruled
    # on 2026-12-16 that two builds with different tokens must ship the same text once each
    # whole token is its value, and on 2026-12-17 that no static check of the source or of
    # a payload template remains (#11188). Four losses are accepted: a secret replaced by a
    # constant, code no render reaches, a builder that walks the stack or the heap to its
    # parent's memory, which holds a sentinel or a stub and never a real secret, and a tiny
    # answer derived from a token, such as one bit of a hash or which of two secrets sorts
    # first. (ADR-0046)
    place = first_difference(got_a, got_b, value_a, value_b, mark_a)
    if place is not None:
        raise BuilderError(
            "a secret must ship whole or not at all: two builds that gave each secret "
            f"another token differ at {place}"
        )
    return Shipped(
        cast(Built, replaced(got_a, value_a)), cast(Built, replaced(got_a, mark_a))
    )


def _failed(
    got_a: Built | BuilderError,
    got_b: Built | BuilderError,
    mark_a: Swap,
    mark_b: Swap,
) -> BuilderError:
    """The one error of two builds of which at least one failed, with each token as `${key}`."""
    shown_a = mark_a(str(got_a)) if isinstance(got_a, BuilderError) else None
    shown_b = mark_b(str(got_b)) if isinstance(got_b, BuilderError) else None
    if shown_a is not None and shown_a == shown_b:
        return BuilderError(shown_a)
    return BuilderError(
        "a secret must ship whole or not at all: the builds that gave each secret "
        f"another token failed differently (first: {shown_a or 'built'}; "
        f"second: {shown_b or 'built'})"
    )


def _fork(
    ctx: Mapping[str, Any],
    role_dir: Path,
    sources: Sources,
    keys: Collection[str],
    entry: str,
) -> tuple[int, int]:
    """Start a child that builds with `ctx`, and return its process id and read end."""
    read, write = os.pipe()
    with warnings.catch_warnings():
        # DECIDED: fork though a pytest-xdist worker runs threads. The child runs only its
        # main thread, takes no lock those threads hold, writes only to its pipe and leaves
        # through os._exit, so it neither flushes nor runs the parent's exit handlers.
        warnings.simplefilter("ignore", DeprecationWarning)
        pid = os.fork()
    if pid == 0:
        os.close(read)
        _child(write, role_dir, sources, ctx, keys, entry)
    os.close(write)
    return pid, read


def _collect(pid: int, read: int) -> Built | BuilderError:
    """What the child `pid` wrote to `read`, or the error it reported."""
    with os.fdopen(read, "rb") as pipe:
        data = pipe.read()
    _, status = os.waitpid(pid, 0)
    try:
        return _reply(data, os.waitstatus_to_exitcode(status))
    except BuilderError as exc:
        return exc


def _child(
    pipe: int,
    role_dir: Path,
    sources: Sources,
    ctx: Mapping[str, Any],
    keys: Collection[str],
    entry: str,
) -> NoReturn:
    code = 1
    try:
        try:
            built = _built(role_dir, sources, ctx, keys, entry)
            text = json.dumps({"built": built}, allow_nan=False)
        # A builder is the role's own code, so whatever it raises is its role's failure.
        except BaseException as exc:
            text = json.dumps({"error": f"{type(exc).__name__}: {exc}"})
        data = text.encode()
        while data:
            data = data[os.write(pipe, data) :]
        code = 0
    finally:
        os._exit(code)


def _built(
    role_dir: Path,
    sources: Sources,
    ctx: Mapping[str, Any],
    keys: Collection[str],
    entry: str,
) -> dict[str, list[object]]:
    wrapped = wrap(ctx, keys)
    files = _entry(role_dir, sources, entry)(wrapped)
    if type(files) is not dict:
        raise TypeError(
            f"`{entry}` returns a dict of files, not {type(files).__name__}"
        )
    built: dict[str, list[object]] = {}
    for name, documents in files.items():
        if type(name) is not str or type(documents) is not list:
            raise TypeError(f"`{entry}` maps each file name to a list of documents")
        if not documents:
            raise ValueError(f"{name} holds no document")
        built[name] = [plain(document) for document in documents]
    return built


def _reply(data: bytes, code: int) -> Built:
    """The file map the child wrote, its shape checked.

    Raises:
        BuilderError: The child reported the builder's failure, or wrote no file map.
    """
    try:
        reply = json.loads(data)
    except ValueError:
        reply = None
    if type(reply) is dict and type(error := reply.get("error")) is str:
        raise BuilderError(error)
    built = reply.get("built") if type(reply) is dict else None
    if type(built) is not dict or not all(
        type(docs) is list and docs and all(type(doc) is dict for doc in docs)
        for docs in built.values()
    ):
        raise BuilderError(
            f"ValueError: the builder's process exited {code} with no file map"
        )
    return built


def _parse(role_dir: Path) -> Sources:
    """Each source file of the builder in `role_dir`, keyed by its path under the role.

    Raises:
        SyntaxError: A file does not parse.
        ValueError: A part defines an entry function, which its readers look for in
            `builder.py` alone, so the role would ship none of what it writes.
    """
    sources = {
        path.relative_to(role_dir).as_posix(): ast.parse(path.read_text(), str(path))
        for path in builder_files(role_dir)
    }
    for rel, tree in sources.items():
        if rel == BUILDER_FILE:
            continue
        for name in _top_level_names(tree) & ENTRIES:
            raise ValueError(f"{rel} defines `{name}`, which belongs in {BUILDER_FILE}")
    return sources


def _top_level_names(tree: ast.Module) -> set[str]:
    """Each name a module defines at its top level, by `def`, `class` or assignment."""
    names = set()
    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names.add(node.name)
        elif isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names.update(t.id for t in targets if isinstance(t, ast.Name))
    return names


# DECIDED: a builder splits into a package of parts the render finds by path, not into
# files a `builder.py` loads at run time, because each reader of a builder's source reads
# `lib.repo_paths.builder_files`, and a file loaded by a path the builder computes is in no
# such list.
def _entry(role_dir: Path, sources: Sources, entry: str) -> Callable[[object], object]:
    """The function `entry` of `builder.py` once it has run, with its parts importable.

    Only the child calls it, which exits once the builder returns, so nothing is unloaded.

    Raises:
        ValueError: `builder.py` defines no `entry`.
        Exception: Whatever `builder.py` raises at its top level.
    """
    package = f"{PACKAGE}.{role_dir.name}"
    parts: dict[str, tuple[Path, ast.Module]] = {}
    for rel, tree in sources.items():
        if rel.startswith(f"{BUILDER_LIB}/"):
            parts[f"{package}.{BUILDER_LIB}.{Path(rel).stem}"] = (role_dir / rel, tree)
    sys.meta_path.insert(0, _Parts(package, parts))
    module: dict[str, Any] = {"__name__": f"{package}.builder", "__package__": package}
    exec(compile(sources[BUILDER_FILE], str(role_dir / BUILDER_FILE), "exec"), module)
    if entry not in module:
        raise ValueError(f"it defines no `{entry}(ctx)`")
    return module[entry]


class _Parts(importlib.abc.MetaPathFinder, importlib.abc.InspectLoader):
    """Imports the `builder_lib/` parts of the one builder a child loads."""

    def __init__(
        self, package: str, parts: Mapping[str, tuple[Path, ast.Module]]
    ) -> None:
        self.package = package
        self.parts = parts

    @override
    def find_spec(
        self,
        fullname: str,
        path: Sequence[str] | None = None,
        target: ModuleType | None = None,
    ) -> ModuleSpec | None:
        if fullname in (PACKAGE, self.package, f"{self.package}.{BUILDER_LIB}"):
            return ModuleSpec(fullname, self, is_package=True)
        if fullname in self.parts:
            return ModuleSpec(fullname, self, origin=str(self.parts[fullname][0]))
        return None

    @override
    def get_code(self, fullname: str) -> CodeType:
        if fullname in self.parts:
            path, tree = self.parts[fullname]
            return compile(tree, str(path), "exec")
        return compile("", fullname, "exec")

    @override
    def get_source(self, fullname: str) -> None:
        return None
