"""Properties of `parse_citations` over generated prose.

A span is classified on its own: it lands in the support list, the rejected list, or neither,
never both, and each list keeps the order the spans appear in. The property tests run under
the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/lib/tests/facts/test_facts_citations_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

from lib.facts.citations import parse_citations, spans

_CANDIDATES = st.sampled_from(
    [
        "scripts/lib/a.py",
        "docs/x/",
        "scripts/lib/a.py::test_b",
        "scripts/lib/a.py::TestC::test_d",
        "scripts/lib/a.py:func",
        "scripts/lib/a.py:Cls.meth",
        "k8s/vars.yml:a.b-c",
        "docs/a.md:DECIDED: keep it",
        "scripts/lib/a.py:12",
        "docs/a.md:3-9",
        "k8s/vars.yml:12",
        "host:5000",
        "--flag",
        "uv run pytest",
        "a.py",
    ]
)
_FRAGMENTS = st.one_of(
    _CANDIDATES.map(lambda c: f"`{c}`"),
    _CANDIDATES,
    st.sampled_from(["`", "```", "\n", " ", "#", " "]),
    st.text(alphabet=st.sampled_from("ab/.:`\n _-#"), max_size=12),
)
_TEXT = st.lists(_FRAGMENTS, max_size=20).map("".join)


@given(text=_TEXT)
def test_each_span_lands_in_at_most_one_list_and_each_list_keeps_document_order(text):
    cites, rejects = parse_citations(text)

    expected_cites, expected_rejects = [], []
    for span in spans(text):
        span_cites, span_rejects = parse_citations(f"`{span}`")
        assert len(span_cites) + len(span_rejects) <= 1
        expected_cites += span_cites
        expected_rejects += span_rejects

    assert cites == expected_cites
    assert rejects == expected_rejects
