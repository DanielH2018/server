"""The joins and gaps `pipeline_timeline.py` derives from each store's own line or record shape."""

import json
import subprocess
from datetime import date
from pathlib import Path

from lib import host_modules
from dev.pipeline_timeline import (
    ci_runs,
    join,
    lander_journal,
    load_reviews,
    parse_holds,
    parse_landings,
    pull_reviews,
    pulled_reviews,
)


# Two attempts on one PR, copied in shape from daniel-box's `landing-annotation` journal.
LEDGER = [
    "1000.5 daniel-box landing-annotation[11]: event=landing pr=5598 sha= "
    'verdict=pr-ci-red cause= exit=1 total=100 tags=none lock=0 holder="" kick=',
    "5000.0 daniel-box landing-annotation[12]: event=landing pr=5598 sha=10e3878b "
    'verdict=settled cause= exit=0 total=600 tags=media-volume lock=0 holder="" kick=',
    "6000.0 daniel-box landing-annotation[13]: event=landing pr=unknown sha= "
    'verdict=aborted cause= exit=1 total=3 tags=none lock=0 holder="" kick=',
    "-- No entries --",
]

LANDER = [
    "0.0 daniel-box uv[1]: #5586 batch 5575: ineligible, it changes the lander's own "
    "surface: pyproject.toml",
    "36000.0 daniel-box uv[2]: #5586 batch 5575: ineligible, it changes the lander's own "
    "surface: pyproject.toml",
    "36000.0 daniel-box uv[2]: #5586 batch 5575: ineligible, the head moved since the "
    "review (abc -> def)",
    "36000.0 daniel-box uv[2]: 40 PRs in the last records, 2 still open",
]


def test_landings_take_the_first_start_and_the_last_end():
    rows = parse_landings(LEDGER)

    assert rows == {
        5598: {
            "land_start": 900.5,
            "land_end": 5000.0,
            "landings": [
                {"verdict": "pr-ci-red", "seconds": 100.0},
                {"verdict": "settled", "seconds": 600.0},
            ],
        }
    }


def test_holds_keep_the_longest_reason_and_its_span():
    assert parse_holds(LANDER) == {
        5586: {"held_by": "it changes the lander's own surface", "held_h": 10.0}
    }


def test_review_start_is_the_save_time_minus_the_phases(tmp_path):
    record = {
        "pr": "https://github.com/DanielH2018/server/pull/5633",
        "durations": {"implement": 600, "review": 120.0, "note": "not a number"},
        "findings": [{"title": "a"}, {"title": "b"}],
    }
    (tmp_path / "5610-20261018T173246Z.json").write_text(json.dumps(record))
    (tmp_path / "5611-20261018T173246Z.json").write_text(json.dumps({"pr": ""}))
    (tmp_path / "5612-20261018T173246Z.json").write_text("{not json")

    reviews = load_reviews(tmp_path)

    saved = 1792344766.0  # 2026-10-18T17:32:46Z
    assert reviews == {
        5633: {
            "issue": 5610,
            "batch_start": saved - 720,
            "phases_min": {"implement": 10.0, "review": 2.0},
            "review_findings": 2,
            "fix_rounds": 0,
            "ci_rerun": False,
            "ci_rerun_outcome": "",
            "ci_rerun_jobs": [],
        }
    }


def test_join_derives_each_gap_and_leaves_a_missing_one_none():
    prs = [
        {
            "number": 7,
            "title": "Hand x to Flux",
            "createdAt": "1970-01-01T02:00:00Z",
            "mergedAt": "1970-01-01T05:00:00Z",
        },
        {
            "number": 8,
            "title": "Lock file maintenance",
            "createdAt": "1970-01-01T00:00:00Z",
            "mergedAt": "1970-01-01T01:00:00Z",
        },
    ]
    issues = [{"number": 3, "createdAt": "1970-01-01T00:00:00Z"}]
    landings = {
        7: {
            "land_start": 4 * 3600,
            "land_end": 6 * 3600,
            "landings": [{"verdict": "settled", "seconds": 7200.0}],
        }
    }
    reviews = {
        7: {"issue": 3, "batch_start": 1 * 3600, "phases_min": {"implement": 9.0}}
    }
    holds = {7: {"held_by": "it changes the lander's own surface", "held_h": 1.5}}

    flip, renovate = join(prs, issues, landings, holds, reviews)

    assert {g: flip[g] for g in ("issue_to_batch", "batch_to_pr", "pr_to_land")} == {
        "issue_to_batch": 1.0,
        "batch_to_pr": 1.0,
        "pr_to_land": 2.0,
    }
    assert (flip["land_to_merge"], flip["merge_to_done"]) == (1.0, 1.0)
    assert flip["held_by"] == "it changes the lander's own surface"
    assert renovate["issue"] is None
    assert renovate["pr_to_land"] is None
    assert renovate["held_by"] == ""


def test_pull_reviews_reads_the_host_into_a_local_directory(tmp_path, monkeypatch):
    seen = []

    def fake_run(cmd, **_):
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 23, "", "rsync: connection refused\n")

    monkeypatch.setattr(subprocess, "run", fake_run)
    dest = tmp_path / "reviews-daniel-server"

    why = pull_reviews("daniel-server", dest)

    assert why == "exit 23: rsync: connection refused"
    assert dest.is_dir()
    assert seen[0][0] == "rsync"
    assert seen[0][-2:] == ["daniel-server:.local/state/fanout-review/", f"{dest}/"]
    assert not any(
        a.startswith("--delete") or a == "--remove-source-files" for a in seen[0]
    )


def test_a_batch_the_agent_user_ran_joins_its_pr_from_the_last_good_copy(
    tmp_path, monkeypatch, capsys
):
    record = {
        "pr": "https://github.com/DanielH2018/server/pull/13638",
        "durations": {"implement": 600},
    }

    def fake_run(cmd, **_):
        if cmd[-2].startswith("daniel-server:"):
            return subprocess.CompletedProcess(cmd, 23, "", "rsync: refused\n")
        Path(cmd[-1], "13634-20261226T141722Z.json").write_text(json.dumps(record))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    stale = tmp_path / "reviews-daniel-server"
    stale.mkdir()

    copies = pulled_reviews(["daniel-server", "claude@daniel-box"], tmp_path)

    assert copies == [stale, tmp_path / "reviews-claude@daniel-box"]
    assert load_reviews(copies[1])[13638]["issue"] == 13634
    assert "daniel-server reviews not pulled: exit 23" in capsys.readouterr().err


def test_the_lander_journal_reads_the_packaged_unit(monkeypatch):
    seen = []

    def fake_run(cmd, **_):
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "1 line\n", "")

    monkeypatch.setattr(subprocess, "run", fake_run)

    assert lander_journal("2026-10-28") == ["1 line"]
    assert seen[0][0] == "journalctl"
    assert "--unit=homelab-claude-fanout-server-lander.service" in seen[0]


def test_the_ci_runs_are_read_from_the_day_the_oldest_pr_was_opened():
    asked = []

    def read(since, until, workflow):
        asked.append((since, until, workflow))
        return []

    prs = [{"createdAt": f"2026-12-{day}T23:00:00Z"} for day in (24, 21, 26)]
    assert ci_runs(prs, date(2026, 12, 28), read) == []
    assert ci_runs([], date(2026, 12, 28), read) == []
    assert asked == [(date(2026, 12, 21), date(2026, 12, 28), "ci.yml")]
