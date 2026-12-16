"""A small named-entry registry shared by this repo's CLI dispatchers.

Same shape as monitor-bridge's ``CHECKS`` list (``k8s/roles/monitor-bridge/files/
check.py``), generalised: a name maps to a description and a callable, plus optional flags.
monitor-bridge itself keeps its own copy (it ships inside a container image and must not import
from ``scripts/``); this module is for everything that CAN import from ``scripts/`` —
``probe.py``.

The name carries the ``cli_`` prefix because monitor-bridge's copy is
``k8s/roles/monitor-bridge/files/registry.py``, and both directories sit on
``pythonpath``. That role's module is imported bare (``import registry``, from inside the
container image), so a second top-level ``registry`` would shadow one of them depending on
``sys.path`` order. The ``no-two-import-roots-share-a-module-basename`` row of
``tests/repo/census_rows/test_census_rows_python.py`` enforces the separation.

Argparse still owns argument parsing in every caller. This module owns two things argparse
does not: a `--list` renderer, and a completeness guard so a new entry point can't ship
unregistered. It has no ``CHECKS_ONLY``/``CHECKS_SKIP`` selection; monitor-bridge keeps its own.

Import it from the installed root, as any other ``lib`` module::

    from lib.cli_registry import Registry, package_entry_points
"""

import dataclasses
import importlib
import inspect
import pkgutil
from collections.abc import Callable, Collection, Iterable, Iterator
from types import ModuleType


@dataclasses.dataclass
class Entry:
    name: str
    description: str
    func: Callable[..., int] | None
    module: str | None = None
    flags: frozenset = dataclasses.field(default_factory=frozenset)


class Registry:
    """An ordered set of named entries.

    Each entry carries a description, a callable, an optional `module` (which package
    submodule backs it, for the completeness guard below) and optional `flags`
    (caller-defined markers, e.g. "verdict" for "main() ends the output with a verdict line").
    """

    def __init__(self, label: str = "registry") -> None:
        self.label = label
        self._entries: dict[str, Entry] = {}

    def add(
        self,
        name: str,
        func: Callable[..., int] | None,
        description: str = "",
        module: str | None = None,
        flags: Iterable[str] = (),
    ) -> Callable[..., int] | None:
        if name in self._entries:
            raise ValueError(f"{self.label}: duplicate entry {name!r}")
        self._entries[name] = Entry(name, description, func, module, frozenset(flags))
        return func

    def __contains__(self, name: object) -> bool:
        return name in self._entries

    def __iter__(self) -> Iterator[Entry]:
        return iter(self._entries.values())

    def __len__(self) -> int:
        return len(self._entries)

    def names(self) -> list[str]:
        return list(self._entries)

    def get(self, name: str) -> Entry:
        return self._entries[name]

    def render_list(self) -> list[str]:
        """One `name  description` line per entry, sorted by name, for a `--list` flag."""
        width = max((len(n) for n in self._entries), default=0)
        return [
            f"{name.ljust(width)}  {entry.description}".rstrip()
            for name, entry in sorted(self._entries.items())
        ]

    def covered_modules(self) -> set[str]:
        return {e.module for e in self._entries.values() if e.module}

    def assert_complete(self, expected_modules: Iterable[str]) -> None:
        """Raise if the registered `module` set doesn't exactly match `expected_modules`.

        This is the completeness guard: pass `package_entry_points(pkg)` as
        `expected_modules` to assert every public entry point in `pkg` is registered.
        """
        expected = set(expected_modules)
        covered = self.covered_modules()
        missing = expected - covered
        extra = covered - expected
        if missing or extra:
            raise AssertionError(
                f"{self.label}: registry does not match {sorted(expected)} — "
                f"missing {sorted(missing)}, extra (registered but not expected) {sorted(extra)}"
            )


def package_entry_points(
    package: ModuleType, prefixes: Collection[str] = ("run", "main")
) -> list[str]:
    """Submodule names directly under `package` that define a run/main entry point.

    A module qualifies when it defines, at module scope, a function named exactly one of
    `prefixes` (e.g. "main") or prefixed with one of them plus an underscore (e.g.
    "run_health") — `probe_lib/health.py`'s `run_health` and `scripts/validate/*.py`'s
    `main` both match the same call. Only functions the module itself DEFINES count — a
    `run_x` imported from elsewhere doesn't make the importing module an entry point.
    `package` must already be imported (its `__path__` is what's walked); private modules
    (leading `_`) and subpackages are skipped. Used to build the `expected_modules` a
    completeness guard checks a registry against.
    """
    names = []
    for modinfo in pkgutil.iter_modules(package.__path__):
        if modinfo.name.startswith("_") or modinfo.ispkg:
            continue
        mod = importlib.import_module(f"{package.__name__}.{modinfo.name}")
        hit = any(
            inspect.isfunction(obj)
            and obj.__module__ == mod.__name__
            and (name in prefixes or any(name.startswith(f"{p}_") for p in prefixes))
            for name, obj in vars(mod).items()
        )
        if hit:
            names.append(modinfo.name)
    return sorted(names)
