"""`files/check_table.py` against the registry, the gates, the env, SOPS and the deploy's reading.

The table is the one place a check is declared. The registry and the gate sets
derive from it in Python, and the docs fragments derive from it through
`scripts/renderer/template_filters/py_table.py`, which parses the module instead of running it. What is
left to check is that each derivation reads what the table says.

The rows carry no secret, so nothing here reads one.
"""

import dataclasses
from pathlib import Path

import check
import registry
from bridge.types import PushCheck
from check_table import CHECKS
from renderer.template_filters.py_table import py_table


_TABLE = Path(__file__).resolve().parents[2] / "files" / "check_table.py"
_GATES = frozenset({"b2_reachable", "wan_reachable"})


def test_each_name_appears_once():
    names = [row.name for row in CHECKS]
    assert len(names) == len(set(names)), sorted(n for n in names if names.count(n) > 1)


def test_the_registry_runs_every_row_gate_rows_first_in_table_order():
    registered = [c.name for c in registry.build_checks()]
    # Named members, so an empty table cannot make both sides equal and empty.
    assert {"n8n", "host_packages"} <= set(registered)
    gates = [row.name for row in CHECKS if row.is_gate]
    assert registered == gates + [row.name for row in CHECKS if not row.is_gate]
    assert {c.fn for c in registry.build_checks()} == {row.fn for row in CHECKS}


def test_the_gate_rows_are_the_two_gates_the_run_loop_skips_by():
    # fact: k8s/roles/monitor-bridge/CLAUDE.md#Gates and hysteresis
    assert {row.name for row in CHECKS if row.is_gate} == _GATES == set(check.GATE_SKIP)


def test_every_registered_check_carries_its_rows_gate():
    assert {c.name: c.gate for c in registry.build_checks()} == {
        row.name: row.gate for row in CHECKS
    }
    assert {"host_packages"} <= {row.name for row in CHECKS if row.gate == "prometheus"}


def test_the_deploy_reads_every_field_but_fn_off_each_row():
    """`py_table` keeps only literal arguments, so a computed value would vanish from the docs.

    A `gate` or `runbook` built from a constant would read as absent in the generated fragments
    while the registry used it. Comparing the parsed table to the imported one catches that
    before a fragment is written.
    """
    parsed = py_table(_TABLE.read_text(), "CHECKS")
    defaults = {
        f.name: f.default
        for f in dataclasses.fields(PushCheck)
        if f.default is not dataclasses.MISSING
    }
    assert len(parsed) == len(CHECKS) >= 16
    for row, read in zip(CHECKS, parsed, strict=True):
        expected = dataclasses.asdict(row)
        del expected["fn"]
        assert {**defaults, **read} == expected, row.name
