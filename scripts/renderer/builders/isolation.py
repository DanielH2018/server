"""A role's builder, run in a process of its own that hands back plain data (ADR-0046).

A builder is code the render runs, and a patch it makes to its process holds for every line
that process runs after it. `run_builder` forks a child for each call. The child loads the
builder, calls its entry with the context, and writes the documents back through a pipe as
JSON, then exits. The parent reads that JSON, checks its shape and returns it. So the
process that serializes every role runs no builder code, and no patch one builder makes
reaches another role, `role.texts` or the YAML writer.

The child takes only exact dicts, lists, text, numbers, booleans and `SecretRef`s, so no
object of a builder's own class decides how its documents are encoded. A builder can still
change its own secrets before it returns them, which `secret_uses.refused_uses` refuses in
its source before `role.build` calls this module.

Typical usage example:

    built = run_builder(role_dir, builder_source.parse(role_dir), ctx, keys, "manifests")
"""

import ast
import importlib.abc
import json
import os
import sys
import warnings
from collections.abc import Collection, Mapping, Sequence
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import CodeType, ModuleType
from typing import Any, NoReturn, override

from lib.repo_paths import BUILDER_FILE, BUILDER_LIB
from renderer.builders.secret import SecretRef, wrap
from renderer.builders.source import PACKAGE, Sources

type Manifest = dict[str, Any]
type Built = dict[str, list[Manifest]]

_SCALARS = frozenset({str, int, float, bool})


class BuilderError(Exception):
    """A builder failed in its own process; the message reads `<type>: <what it raised>`."""


def run_builder(
    role_dir: Path,
    sources: Sources,
    ctx: Mapping[str, Any],
    keys: Collection[str],
    entry: str,
) -> Built:
    """Each file the builder's `entry` writes for `ctx`, built in a child process.

    The caller runs `source.refusals` first: this function runs whatever `sources` holds.

    Args:
        role_dir: The role's directory, which holds the builder.
        sources: The builder's files, as `source.parse` read them.
        ctx: The role's render context.
        keys: The secret keys, whose values the builder reads as `SecretRef`.
        entry: The builder function to call: `manifests`, `verify` or `precheck`.

    Returns:
        Each file's documents, with each `SecretRef` as its string.

    Raises:
        BuilderError: The builder raised, defines no `entry`, writes a file with no
            document, returns a value no JSON holds, or its process replied with nothing a
            file map reads as.
    """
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
    with os.fdopen(read, "rb") as pipe:
        data = pipe.read()
    _, status = os.waitpid(pid, 0)
    return _reply(data, os.waitstatus_to_exitcode(status))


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
    module = _loaded(role_dir, sources)
    if entry not in module:
        raise ValueError(f"it defines no `{entry}(ctx)`")
    files = module[entry](wrapped)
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
        built[name] = [_data(document) for document in documents]
    return built


def _data(value: object) -> object:
    """`value` as JSON holds it, each `SecretRef` as its string.

    Raises:
        TypeError: `value` holds a type other than a dict with text keys, a list, a tuple,
            text, a number, a boolean, None or a `SecretRef`.
    """
    kind = type(value)
    if kind is SecretRef:
        return f"{value}"
    if isinstance(value, dict) and kind is dict:
        data = {}
        for key, item in value.items():
            if type(key) is not str:
                raise TypeError(f"a manifest key is text, not {type(key).__name__}")
            data[key] = _data(item)
        return data
    if isinstance(value, list | tuple) and kind in (list, tuple):
        return [_data(item) for item in value]
    if value is None or kind in _SCALARS:
        return value
    raise TypeError(
        "a builder returns dicts, lists, text, numbers and booleans, not "
        + kind.__name__
    )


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


# DECIDED: a builder splits into a package of parts the render finds by path, not into
# files a `builder.py` loads at run time, because `refusals` must parse every file before any
# of it runs, and a file loaded at run time is never checked.
def _loaded(role_dir: Path, sources: Sources) -> dict[str, Any]:
    """The namespace of `builder.py` once it has run, with its parts importable.

    Only the child calls it, which exits once the builder returns, so nothing is unloaded.
    """
    package = f"{PACKAGE}.{role_dir.name}"
    parts: dict[str, tuple[Path, ast.Module]] = {}
    for rel, tree in sources.items():
        if rel.startswith(f"{BUILDER_LIB}/"):
            parts[f"{package}.{BUILDER_LIB}.{Path(rel).stem}"] = (role_dir / rel, tree)
    sys.meta_path.insert(0, _Parts(package, parts))
    module: dict[str, Any] = {"__name__": f"{package}.builder", "__package__": package}
    exec(compile(sources[BUILDER_FILE], str(role_dir / BUILDER_FILE), "exec"), module)
    return module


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
