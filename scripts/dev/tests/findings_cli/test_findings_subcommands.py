"""findings.py's parser and dispatch read one table, `findings_lib/command_table.py:SUBCOMMANDS`.

Each check runs against the real tree and against a planted handler or parser it must flag.

Run: uv run pytest scripts/dev/tests/findings_cli/test_findings_subcommands.py
"""

import argparse
import importlib
import inspect
import pkgutil
from pathlib import Path
from types import ModuleType

import dev.findings_lib as findings_lib
from dev import findings
from dev.findings_lib.command_table import BY_NAME, SUBCOMMANDS, build_parser

COMMAND_MODULES = frozenset({"claim_cli", "report_cli", "withhold_cli", "register_cli"})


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


def test_the_parser_and_the_dispatch_read_one_table():
    parser = build_parser("findings")
    sub = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    names = [s.name for s in SUBCOMMANDS]
    assert list(sub.choices) == names == list(BY_NAME)
    assert len(names) == 22
    assert findings._READS_WORKTREES <= set(names)


def test_every_handler_is_registered_and_no_module_builds_its_own_parser():
    modules = _findings_modules()
    assert COMMAND_MODULES <= {m.__name__.rpartition(".")[2] for m in modules}
    assert _unregistered_handlers(modules) == []
    sources = {m.__file__ or "": Path(m.__file__ or "").read_text() for m in modules}
    assert _parsers_outside_the_declaration(sources) == []


def test_a_planted_handler_or_parser_outside_the_table_is_flagged():
    planted = ModuleType("dev.findings_lib.planted")

    def cmd_planted(args, tools):
        return 0

    cmd_planted.__module__ = planted.__name__
    vars(planted)["cmd_planted"] = cmd_planted
    assert _unregistered_handlers([planted]) == ["dev.findings_lib.planted.cmd_planted"]
    stray = {"findings_lib/planted.py": 'sub.add_parser("planted", help="x")\n'}
    assert _parsers_outside_the_declaration(stray) == ["findings_lib/planted.py"]
