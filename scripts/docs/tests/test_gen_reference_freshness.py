"""docs.reference.freshness: the ranking and the table, from synthetic PageFreshness rows."""

from docs.reference import freshness as g
from lib.doc_freshness import PageFreshness

A = PageFreshness(
    "docs/a.md", "2026-08-01", [("x.py", "2026-09-01")], [("x.py", "2026-09-01")]
)
B = PageFreshness("docs/adr/b.md", "2026-07-01", [], [])
C = PageFreshness(
    "docs/c.md",
    "2026-08-15",
    [("y.py", "2026-09-01"), ("z.py", "2026-09-02")],
    [("y.py", "2026-09-01"), ("z.py", "2026-09-02")],
)


def test_the_page_carries_the_provenance_banner():
    out = g.render_markdown([A])
    assert out.startswith("---\ngenerated_from: scripts/docs/reference/freshness.py\n")
    assert "3 hand-written page(s)" in g.render_markdown([A, B, C])
