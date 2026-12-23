"""The probe parser census row: `cli_parser.py` builds no subcommand's parser.

The row sits in its own module, as the neighbouring `_*_row.py` rows do, and
`test_census_rows_layout.py` imports it into `ROWS`.
"""

import ast

from _row_table import Census, Subject

CLI_PARSER = "scripts/diagnostics/probe_lib/cli_parser.py"


def _named_subparsers(subject: Subject) -> list[str]:
    """Each `add_parser("<name>", ...)` call, which names one subcommand in the file."""
    return [
        f"line {node.lineno}: add_parser({node.args[0].value!r})"
        for node in ast.walk(ast.parse(subject.text))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "add_parser"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
    ]


CLI_PARSER_NAMES_NO_SUBCOMMAND = Census(
    name="probe-cli-parser-names-no-subcommand",
    reason=(
        "Each probe.py subcommand declares its parser once, as a `Subcommand` in the probe_lib "
        "module that backs it, and `subcommands.py` lists the declarations. A subparser built "
        "in `cli_parser.py` is a second registration path: its name, help and arguments drift "
        "from the module that reads them, and `cli_parser.py` grows with every probe. Declare "
        "the subcommand in its own module and add it to `subcommands.SUBCOMMANDS`."
    ),
    files=lambda: [CLI_PARSER],
    offence=_named_subparsers,
    red=(
        Subject("a.py", 'sub.add_parser("metric", help="Prometheus instant query")\n'),
        Subject(
            "b.py", 'sub.add_parser(\n    "flux",\n    **verdict_help(*FLUX),\n)\n'
        ),
    ),
    green=(
        Subject("a.py", "parser = sub.add_parser(self.name, help=self.help)\n"),
        Subject("b.py", "sub = parser.add_subparsers(dest='cmd')\n"),
    ),
    must_find=frozenset({CLI_PARSER}),
)
