import pytest

from dev import duplicate_blocks
from dev.duplicate_blocks import Baseline, Comparison, block_counts

# The shape scb-check 0.2.0's `reporting/render.py` prints: entries joined by a blank line, a
# clone group listing each instance under a `┌─ path:line` marker.
REPORT = """\
duplicate-structure: duplicated block (12 lines, 2 instances)
   ┌─ scripts/a.py:10
   │
 10 │ def one():
   │
   ┆
   ┌─ scripts/b.py:120
   │
120 │ def two():
   │

warning[dict-get-none]: matches slop pattern
   ┌─ scripts/c.py:4:5
   │
 4 │ x = d.get(k, None)
   │

erosion: function `big` exceeds complexity threshold
  ┌─ scripts/c.py:30
  │
30 │ def big():
  │
  = complexity: 14, sloc: 40 (threshold: complexity > 10)

duplicate-structure: duplicated block (10 lines, 2 instances)
  ┌─ scripts/a.py:50
  │
50 │ for x in y:
  │
  ┆
  ┌─ scripts/a.py:80
  │
80 │ for p in q:
  │
"""

HEADER = "# accepted blocks\n#\n"


def test_only_clone_entries_are_counted_per_file():
    assert block_counts(REPORT) == {"scripts/a.py": 3, "scripts/b.py": 1}


def test_a_scan_the_baseline_holds_is_clean(tmp_path):
    report = tmp_path / "scb.txt"
    report.write_text(REPORT)
    baseline = tmp_path / "baseline.txt"
    baseline.write_text(HEADER + "scripts/a.py 3\nscripts/b.py 1\n")
    assert duplicate_blocks.main([str(report)], baseline) == 0


def test_a_new_block_is_flagged(tmp_path, capsys):
    report = tmp_path / "scb.txt"
    report.write_text(REPORT)
    baseline = tmp_path / "baseline.txt"
    baseline.write_text(HEADER + "scripts/a.py 1\n")
    assert duplicate_blocks.main([str(report)], baseline) == 1
    out = capsys.readouterr().out
    assert "scripts/a.py 3 (baseline 1)" in out
    assert "scripts/b.py 1 (baseline 0)" in out


def test_a_removed_block_is_advice_not_a_failure():
    baseline = Baseline.parse("scripts/a.py 3\nscripts/b.py 1\n")
    result = Comparison.of({"scripts/a.py": 2}, baseline)
    assert result.over == []
    assert result.under == [("scripts/a.py", 2, 3), ("scripts/b.py", 0, 1)]


def test_write_keeps_the_header_and_records_the_scan(tmp_path):
    report = tmp_path / "scb.txt"
    report.write_text(REPORT)
    baseline = tmp_path / "baseline.txt"
    baseline.write_text(HEADER + "scripts/old.py 2\n")
    assert duplicate_blocks.main([str(report), "--write"], baseline) == 0
    assert baseline.read_text() == HEADER + "scripts/a.py 3\nscripts/b.py 1\n"
    assert duplicate_blocks.main([str(report)], baseline) == 0


@pytest.mark.parametrize(
    "report",
    [
        "\n",
        "erosion: function `big` exceeds complexity threshold\n  ┌─ scripts/c.py:30\n",
        REPORT.replace(".py:", ".py:1:"),
    ],
    ids=["empty", "no clone entry", "instance lines in another format"],
)
def test_a_report_without_a_clone_entry_is_refused(tmp_path, capsys, report):
    path = tmp_path / "scb.txt"
    path.write_text(report)
    baseline = tmp_path / "baseline.txt"
    baseline.write_text(HEADER + "scripts/a.py 3\n")
    assert duplicate_blocks.main([str(path)], baseline) == 1
    assert duplicate_blocks.main([str(path), "--write"], baseline) == 1
    assert baseline.read_text() == HEADER + "scripts/a.py 3\n"
    assert "holds no duplicated-block entry" in capsys.readouterr().out
