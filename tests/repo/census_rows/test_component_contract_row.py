"""The `CLAUDE.md` half of the census row in `_component_contract_row.py`.

The row's own red and green subjects carry `component.yml` text alone, and a fixture has no
`CLAUDE.md` beside it, so these hold the doc parser directly.

Run: uv run pytest tests/repo/census_rows/test_component_contract_row.py
"""

from _component_contract_row import SOURCED_COMPONENTS, doc_gaps
from _helpers import REPO


def test_a_doc_contract_section_with_every_field_is_clean():
    doc = (
        "## Autonomous-role contract (x)\n\n"
        "- **Scope:** a\n- **Mode:** b\n- **Abort valve:** c\n- **Evidence:** d\n"
        "- **Next-run review:** e\n"
    )
    assert doc_gaps(doc) == []


def test_a_doc_contract_section_with_no_next_run_review_is_flagged():
    doc = (
        "## Autonomous-role contract (x)\n\n"
        "- **Scope:** a\n- **Mode:** b\n- **Abort valves:** c\n- **Evidence:** d\n"
    )
    assert doc_gaps(doc) == ["Next-run review"]


def test_a_doc_contract_section_missing_a_field_is_flagged_though_another_has_it():
    doc = (
        "## Autonomous-role contract (x)\n\n"
        "- **Scope:** a\n- **Mode:** b\n- **Abort valves:** c\n- **Evidence:** d\n"
        "- **Next-run review:** e\n\n"
        "## Autonomous-role contract (y)\n\n"
        "- **Scope:** a\n- **Mode:** b\n- **Evidence:** d\n- **Next-run review:** e\n"
    )
    assert doc_gaps(doc) == ["Abort valves"]


def test_a_doc_with_no_contract_section_reads_as_none():
    assert doc_gaps("## Something else\n\n- **Scope:** a\n") is None


_SOURCED_DOC = (
    "## Autonomous-role contract (x)\n\n"
    "- **Scope:** a\n- **Mode:** b\n- **Abort valves:** c\n- **Evidence:** d\n"
    "- **Next-run review:** e\n"
)


def test_a_sourced_doc_with_its_authoritative_sources_is_clean():
    doc = _SOURCED_DOC + "- **Authoritative sources:** f\n"
    assert doc_gaps(doc, sourced=True) == []


def test_a_sourced_doc_with_no_authoritative_sources_is_flagged():
    assert doc_gaps(_SOURCED_DOC, sourced=True) == ["Authoritative sources"]
    assert doc_gaps(_SOURCED_DOC) == []


def test_every_sourced_component_has_a_contract_doc():
    missing = [
        name
        for name in sorted(SOURCED_COMPONENTS)
        if not (REPO / "hosts" / "components" / name / "CLAUDE.md").is_file()
    ]
    assert missing == []
