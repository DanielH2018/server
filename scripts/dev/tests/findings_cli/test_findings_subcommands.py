"""findings.py's parser and dispatch read one table, `findings_lib/command_table.py:SUBCOMMANDS`.

Each check runs against the real tree and against a planted declaration, handler or parser it
must flag.

Run: uv run pytest scripts/dev/tests/findings_cli/test_findings_subcommands.py
"""

import importlib
import inspect
import pkgutil
from pathlib import Path
from types import ModuleType

import dev.findings_lib as findings_lib
from dev import findings
from dev.findings_lib.cli import Subcommand
from dev.findings_lib.command_table import SUBCOMMANDS

COMMAND_MODULES = frozenset({"claim_cli", "report_cli", "withhold_cli", "register_cli"})


def _unlisted_declarations(modules: list[ModuleType]) -> list[str]:
    """Each `Subcommand` a module declares that `SUBCOMMANDS` does not list."""
    return sorted(
        f"{module.__name__}.{name}"
        for module in modules
        for name, obj in vars(module).items()
        if isinstance(obj, Subcommand) and not any(obj is s for s in SUBCOMMANDS)
    )


def _unregistered_handlers(modules: list[ModuleType]) -> list[str]:
    """Each `cmd_*` function a module defines that no `SUBCOMMANDS` entry runs."""
    runs = {s.run for s in SUBCOMMANDS}
    return sorted(
        f"{module.__name__}.{name}"
        for module in modules
        for name, obj in vars(module).items()
        if name.startswith("cmd_")
        and inspect.isfunction(obj)
        and obj.__module__ == module.__name__
        and obj not in runs
    )


def _parsers_outside_the_declaration(sources: dict[str, str]) -> list[str]:
    """Each file other than `cli.py` that calls `add_parser`, a second registration path."""
    return sorted(
        path
        for path, text in sources.items()
        if not path.endswith("findings_lib/cli.py") and "add_parser(" in text
    )


def _findings_modules() -> list[ModuleType]:
    names = [m.name for m in pkgutil.iter_modules(findings_lib.__path__)]
    return [findings] + [
        importlib.import_module(f"dev.findings_lib.{n}") for n in names
    ]


def test_the_table_lists_the_23_subcommands_main_names():
    names = {s.name for s in SUBCOMMANDS}
    assert len(names) == 23
    assert findings._READS_WORKTREES <= names


def test_every_declaration_and_handler_is_listed_and_no_module_builds_its_own_parser():
    modules = _findings_modules()
    assert COMMAND_MODULES <= {m.__name__.rpartition(".")[2] for m in modules}
    assert _unlisted_declarations(modules) == []
    assert _unregistered_handlers(modules) == []
    sources = {m.__file__ or "": Path(m.__file__ or "").read_text() for m in modules}
    assert _parsers_outside_the_declaration(sources) == []


def test_a_planted_declaration_handler_or_parser_outside_the_table_is_flagged():
    planted = ModuleType("dev.findings_lib.planted")

    def cmd_planted(args, tools):
        return 0

    cmd_planted.__module__ = planted.__name__
    vars(planted)["cmd_planted"] = cmd_planted
    vars(planted)["PLANTED"] = Subcommand(name="planted", help="x", run=cmd_planted)
    assert _unlisted_declarations([planted]) == ["dev.findings_lib.planted.PLANTED"]
    assert _unregistered_handlers([planted]) == ["dev.findings_lib.planted.cmd_planted"]
    stray = {"findings_lib/planted.py": 'sub.add_parser("planted", help="x")\n'}
    assert _parsers_outside_the_declaration(stray) == ["findings_lib/planted.py"]
