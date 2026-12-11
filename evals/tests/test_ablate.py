import os
import re
import sys


sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent_files import doc_without, split_sections, with_doc
from ablate import (
    BASELINE,
    NO_SKILL,
    REPO,
    SWEEP_WEEKDAY,
    agent_source,
    build_skill_arms,
    main,
    summarize,
)

DOC = """# Title
Intro line.

## Alpha
Alpha body.
### Alpha detail
More alpha.

## Beta
```bash
## not a heading, inside a fence
```
Beta body.
"""

AGENT = "---\nname: skeptic\ndescription: d\n---\nYou verify findings.\n"

CASES = [
    {"id": "a/1", "agent": "x", "threshold": "all"},
    {"id": "a/2", "agent": "x", "threshold": "all"},
]


def test_sections_split_on_level_two_headings_outside_fences():
    preamble, sections = split_sections(DOC)
    assert preamble == "# Title\nIntro line.\n\n"
    assert [h for h, _ in sections] == ["Alpha", "Beta"]
    assert "### Alpha detail" in sections[0][1]
    assert "## not a heading" in sections[1][1]


def test_an_ablated_prompt_differs_from_the_baseline_only_by_the_section():
    alpha = split_sections(DOC)[1][0][1]
    baseline = with_doc(AGENT, "CLAUDE.md", DOC)
    ablated = with_doc(AGENT, "CLAUDE.md", doc_without(DOC, "Alpha"))
    assert ablated != baseline
    assert baseline.replace(alpha, "", 1) == ablated
    assert baseline.startswith("---\nname: skeptic\n")


def test_the_whole_doc_arm_is_the_agent_file_unchanged():
    assert with_doc(AGENT, "CLAUDE.md", None) == AGENT


def test_the_skill_arms_are_the_file_as_swept_and_its_frontmatter_alone():
    source = agent_source("coordinate").read_text()
    (base_name, base), (bare_name, bare) = build_skill_arms(["coordinate"])
    assert (base_name, bare_name) == (BASELINE, NO_SKILL)
    assert base["coordinate"] == source
    assert source.startswith(bare["coordinate"])
    assert bare["coordinate"].rstrip().endswith("---")
    assert "## Recap" not in bare["coordinate"]


def test_skill_dry_run_prices_two_arms(tmp_path, capsys):
    case = "coordinate/001-hold-pauses-refills-and-recaps"
    argv = ["skill", "--case", case, "--cost-reports", str(tmp_path), "--dry-run"]
    assert main(argv) == 0
    out = capsys.readouterr().out
    assert "baseline and -skill x 1 case(s) x k=3 = 6 runs" in out
    assert "2 of 2 arm(s) expected to finish" in out


def test_sweep_weekday_matches_the_timer():
    timer = (
        REPO / "hosts/components/eval-sweep/units/homelab-eval-sweep.timer"
    ).read_text()
    m = re.search(r"^OnCalendar=(Mon|Tue|Wed|Thu|Fri|Sat|Sun) ", timer, re.M)
    assert m, "the eval sweep timer no longer names a weekday"
    # Python's weekday() counts Monday as 0.
    timer_weekday = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"].index(m.group(1))
    assert timer_weekday == SWEEP_WEEKDAY


def test_rank_counts_a_row_with_a_form_and_a_size_in_its_tail(tmp_path, capsys):
    log = tmp_path / "instructions.log"
    log.write_text(
        "t [s] bash_path_match Project a/CLAUDE.md trigger=a/x form=head bytes=7\n"
    )
    assert main(["rank", "--log", str(log)]) == 0
    assert capsys.readouterr().out.split() == ["1", "a/CLAUDE.md"]


def test_the_summary_totals_each_arms_passes_and_cost():
    def tally(passes, cost):
        return {"passes": passes, "healthy": 3, "costUsd": cost}

    results = {
        BASELINE: {"a/1": tally(3, 0.5), "a/2": tally(2, 0.25)},
        "single": {"a/1": tally(1, 1.0), "a/2": tally(0, 2.0)},
    }
    run = {"results": results, "stopped": None, "cut_arm": None}
    totals = summarize(run, [BASELINE, "single"], CASES, 3)["totals"]
    assert totals == {
        BASELINE: {"passes": 5, "healthy": 6, "costUsd": 0.75},
        "single": {"passes": 1, "healthy": 6, "costUsd": 3.0},
    }
