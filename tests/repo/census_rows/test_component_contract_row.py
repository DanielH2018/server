"""The `CLAUDE.md` half of the census row in `_component_contract_row.py`.

The row's own red and green subjects carry `component.yml` text alone, and a fixture has no
`CLAUDE.md` beside it, so these hold the doc parser directly.

Run: uv run pytest tests/repo/census_rows/test_component_contract_row.py
"""

from _component_contract_row import doc_gaps

_X = "## Autonomous-role contract (x)\n\n"
_FIELDS_BUT_VALVES = (
    "- **Scope:** a\n- **Mode:** b\n- **Evidence:** d\n"
    "- **Next-run review:** e\n- **Authoritative sources:** f\n"
)


def test_a_doc_contract_section_with_every_field_is_clean():
    assert doc_gaps(f"{_X}{_FIELDS_BUT_VALVES}- **Abort valve:** c\n") == []


def test_a_doc_contract_section_missing_a_field_is_flagged_though_another_has_it():
    complete = f"{_X}{_FIELDS_BUT_VALVES}- **Abort valves:** c\n\n"
    assert doc_gaps(complete + _X + _FIELDS_BUT_VALVES) == ["Abort valves"]


def test_a_doc_with_no_contract_section_reads_as_none():
    assert doc_gaps("## Something else\n\n- **Scope:** a\n") is None
