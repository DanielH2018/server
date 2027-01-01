"""Decision tests for the unattended Renovate agent's pure logic.

Every rule is a `..._is_clean` / `..._is_flagged` pair: a guard that fires on everything and a
guard that fires on nothing are indistinguishable from the passing side alone.

Run: uv run pytest hosts/components/renovate-agent/tests/test_agent_logic.py
"""

import json
from pathlib import Path

import agent_logic as al
import pytest
import host_lib
import renovate_agent


def _pr(number: int) -> al.OpenPR:
    return al.OpenPR(number=number, title=f"Update dep {number}", url=f"u/{number}")


def _result(**over) -> str:
    obj = {
        "type": "result",
        "is_error": False,
        "result": "landed #1",
        "total_cost_usd": 4.5,
        "num_turns": 30,
        "permission_denials": [],
        "terminal_reason": "completed",
    }
    obj.update(over)
    return json.dumps(obj)


class TestParseRun:
    def test_warnings_before_the_result_object_are_clean(self) -> None:
        """Claude Code prints a stdin warning before the JSON; the parse scans, not loads."""
        noisy = "Warning: no stdin data received in 3s\n" + _result()
        assert al.parse_run(noisy, 0, False).ok

    def test_an_error_result_is_flagged(self) -> None:
        out = al.parse_run(
            _result(is_error=True, terminal_reason="budget_exceeded"), 0, False
        )
        assert not out.ok
        assert out.error == "budget_exceeded"

    def test_a_nonzero_exit_is_flagged_even_with_a_clean_object(self) -> None:
        assert not al.parse_run(_result(), 1, False).ok

    def test_missing_json_is_flagged(self) -> None:
        out = al.parse_run("claude: command not found\n", 127, False)
        assert not out.ok
        assert "no result JSON" in out.error


def _digest(raw: str, moved: al.Delta, timed_out: bool = False) -> str:
    outcome = al.parse_run(raw, 0, timed_out)
    return al.render_digest(outcome, {"server": moved}, "daniel-box", "/log")[0]


class TestRenderDigest:
    def test_a_clean_run_that_moved_nothing_posts_nothing(self) -> None:
        outcome = al.parse_run(_result(result="Left #1 open."), 0, False)
        still_open = al.delta([_pr(1)], [_pr(1), _pr(2)], {})
        assert al.render_digest(outcome, {"server": still_open}, "box", "/log") == []

    @pytest.mark.parametrize(
        ("session", "extra"),
        [
            ({"permission_denials": [{"tool_name": "Edit"}]}, {}),
            ({"result": "HARNESS-PROBLEM: no gh"}, {}),
            ({}, {"unlanded": ["server#1 red CI"]}),
            ({}, {"unsynced": ["dotfiles#1 landed"]}),
            ({}, {"moved": {"server": None}}),
        ],
        ids=["denied", "harness", "unlanded", "unsynced", "unread"],
    )
    def test_a_run_that_moved_nothing_posts_what_went_wrong(
        self, session, extra
    ) -> None:
        """`is_error: false` means the process ended, not that any PR moved."""
        moved = extra.pop("moved", {"server": al.delta([_pr(1)], [_pr(1)], {})})
        outcome = al.parse_run(_result(**session), 0, False)
        text = al.render_digest(outcome, moved, "box", "/log", **extra)[0]
        assert text.startswith("⚠️")

    def test_a_run_that_resolved_a_pr_is_clean(self) -> None:
        text = _digest(_result(), al.delta([_pr(1), _pr(2)], [_pr(2)], {1: "MERGED"}))
        assert "resolved server#1" in text
        assert "still open: server#2" in text

    def test_a_superseded_pr_is_flagged_not_resolved(self) -> None:
        """Closing a `manual —` bump in favour of a hand-off PR lands nothing."""
        text = _digest(
            _result(result="superseded #1 with #50"),
            al.delta([_pr(1)], [], {1: "CLOSED"}),
        )
        head = text.splitlines()[0]
        assert "resolved" not in head
        assert head.startswith("⚠️")
        assert "closed without merging (superseded or dropped): server#1" in text

    def test_an_unread_state_is_flagged_not_resolved(self) -> None:
        text = _digest(_result(), al.delta([_pr(1)], [], {}))
        assert "resolved" not in text.splitlines()[0]
        assert "state unreadable: server#1" in text

    def test_a_failed_run_leads_with_the_failure(self) -> None:
        text = _digest("", al.delta([_pr(1)], [_pr(1)], {}), timed_out=True)
        assert text.startswith("🚨")

    def test_denials_reach_the_digest(self) -> None:
        text = _digest(
            _result(permission_denials=[{"tool_name": "Edit"}]),
            al.delta([_pr(1)], [], {1: "MERGED"}),
        )
        assert "permission denials: Edit" in text

    def test_long_landing_details_leave_the_measured_message_whole_at_its_ends(
        self,
    ) -> None:
        [measured] = al.render_digest(
            al.parse_run(_result(result=""), 0, False),
            {"server": al.delta([_pr(1)], [_pr(1)], {})},
            "daniel-box",
            "/log",
            ["#1 " + "x" * 3000],
        )
        assert len(measured) <= 1850
        assert measured.startswith("⚠️") and measured.endswith("transcript: /log")


class _FakeHost:
    """Answers every process `main()` reaches up to the session unit's end.

    `prs` are the open PRs of the server repository. `transcript`, when set, is what the session unit leaves
    as its transcript in `out`.
    """

    def __init__(
        self, prs: list[int], transcript: str = "", out: Path | None = None
    ) -> None:
        self.prs = prs
        self.transcript, self.out = transcript, out
        self.posts: list[str] = []
        self.spools: set[str | None] = set()
        self.flushed: list[str] = []

    def run(self, argv, cwd=None, timeout=120):
        if argv[:2] == ["systemctl", "start"]:
            # The session unit, which here leaves at most a transcript.
            if self.transcript and self.out:
                (self.out / host_lib.TRANSCRIPT_NAME).write_text(self.transcript)
            return 0, ""
        if argv[:2] == ["systemctl", "show"]:
            return 0, "Result=success\nExecMainStatus=0\n"
        if argv[-1].startswith("repos/o/dots/pulls?"):
            return 0, "[[]]"
        if argv[0] == "gh":
            listed = [
                {
                    "number": n,
                    "title": f"Update dep {n}",
                    "html_url": f"u/{n}",
                    "user": {"login": "renovate[bot]"},
                    "head": {"ref": "renovate/dep"},
                }
                for n in self.prs
            ]
            return 0, json.dumps([listed])
        raise AssertionError(
            f"main() reached a process this test does not answer: {argv}"
        )

    def discord_post(self, webhook, text, _ua, log=None, spool_dir=None):
        self.posts.append(text)
        self.spools.add(spool_dir)
        return True

    def flush_discord_spool(self, spool_dir, webhook, _ua, log=None):
        self.flushed.append(spool_dir)
        return True


def _tools(host: _FakeHost) -> renovate_agent.AgentTools:
    return renovate_agent.AgentTools(
        run=host.run,
        discord_post=host.discord_post,
        flush_discord_spool=host.flush_discord_spool,
    )


class TestPrStates:
    """The digest's merged/closed split rests on this read, so a failed read must not
    come back as a state."""

    def test_a_failed_lookup_is_left_out(self) -> None:
        tools = renovate_agent.AgentTools(run=lambda argv, **kw: (1, "HTTP 502"))
        assert renovate_agent.pr_states("o/r", [1], tools) == {}


def _listed(number: int, login: str) -> dict:
    return {
        "number": number,
        "title": "t",
        "updated_at": "2026-09-30T06:00:00Z",
        "user": {"login": login},
        "head": {"ref": "renovate/dep"},
    }


# Two pages, as `--slurp` joins them.
_LISTING = json.dumps(
    [[_listed(60, "renovate[bot]"), _listed(50, "me")], [_listed(40, "renovate[bot]")]]
)


def _listing_tools() -> renovate_agent.AgentTools:
    """A gh that answers the whole listing of open PRs, and refuses any other read."""

    def run(argv, cwd=None, timeout=120):
        assert argv[:4] == ["gh", "api", "--paginate", "--slurp"]
        assert argv[4].startswith("repos/o/r/pulls?state=open"), "search lags a merge"
        return 0, _LISTING

    return renovate_agent.AgentTools(run=run)


class TestOpenPrs:
    """The Renovate census: every open PR, kept to Renovate's locally."""

    def test_the_census_keeps_only_renovates_prs(self) -> None:
        prs = renovate_agent.open_prs("o/r", _listing_tools())
        assert [pr.number for pr in prs] == [60, 40]

    def test_a_failed_census_raises(self) -> None:
        tools = renovate_agent.AgentTools(run=lambda argv, **kw: (1, "HTTP 502"))
        with pytest.raises(RuntimeError):
            renovate_agent.open_prs("o/r", tools)


def _records(tmp_path) -> list[dict]:
    """The run records main() appended under the config's STATE_DIR."""
    path = tmp_path / "state" / renovate_agent.RUNS_FILE
    return [json.loads(line) for line in path.read_text().splitlines()]


class TestRunRecord:
    """The per-tick line the 30-day usage count reads: measured PRs, not the summary."""

    def test_a_run_records_what_moved_is_clean(self) -> None:
        moved = al.delta(
            [_pr(1), _pr(2), _pr(3)],
            [_pr(3)],
            {1: "MERGED", 2: "CLOSED"},
        )
        outcome = al.parse_run(_result(), 0, False)
        rec = json.loads(al.run_record(100, "ran", "", {"server": moved}, outcome))
        assert rec["merged"] == [1] and rec["closed"] == [2]
        assert rec["left_open"] == [3]
        assert rec["touched"] == []
        assert rec["turns"] == outcome.turns

    def test_a_summarys_harness_problem_lines_reach_the_record(self) -> None:
        summary = (
            "left #3 open\nHARNESS-PROBLEM: uv missing from PATH\nHARNESS-PROBLEM:   \n"
        )
        outcome = al.parse_run(_result(result=summary), 0, False)
        rec = json.loads(al.run_record(100, "ran", "", outcome=outcome))
        assert rec["harness_problems"] == ["uv missing from PATH"]

    @pytest.mark.parametrize(
        "lines, count",
        [
            ([], 0),
            ([[], [], [7]], 0),
            ([[7], [], None, []], 2),
            ([None, [], []], 2),
        ],
        ids=[
            "no runs",
            "newest landed",
            "a skip does not end the row",
            "older lines hold no field",
        ],
    )
    def test_the_count_is_the_newest_sessions_in_a_row_that_landed_nothing(
        self, lines, count
    ) -> None:
        runs = "\n".join(
            al.run_record(
                100, "ran", landed=None if landed is None else {"server": landed}
            )
            for landed in lines
        )
        assert al.unlanded_sessions(runs + "\nnot json\n") == count

    @pytest.mark.parametrize(
        "landed, count",
        [({"server": [], "dotfiles": [1717]}, 1), ({"dotfiles": []}, 0)],
        ids=["the server had an open PR", "the server had none"],
    )
    def test_only_a_session_with_a_server_pr_to_land_counts(
        self, landed, count
    ) -> None:
        """RenovateAgentLandsNothing watches the server's landings, which can fail alone."""
        run = al.run_record(100, "ran", landed=landed)
        assert al.unlanded_sessions(run) == count


class TestDecide:
    @pytest.mark.parametrize(
        "server, dotfiles, run, quiet",
        [
            ([], [_pr(1717)], True, False),
            ([], None, False, False),
        ],
        ids=["dotfiles alone", "none open, one unread"],
    )
    def test_a_session_starts_for_an_open_pr_in_either_repository(
        self, server, dotfiles, run, quiet
    ) -> None:
        """A repository that could not be read never makes the skip quiet."""
        gate = al.decide({"server": server, "dotfiles": dotfiles})
        assert (gate.run, gate.quiet) == (run, quiet)


def _cfg(tmp_path) -> str:
    cfg = tmp_path / "config.env"
    cfg.write_text(
        f"REPO=o/r\nDOTFILES_REPO=o/dots\nREPO_DIR={tmp_path}\n"
        f"EXCHANGE_DIR={tmp_path}/exchange\n"
        f"SESSION_USER=agent\nSTATE_DIR={tmp_path}/state\n"
    )
    return str(cfg)


class TestSkipExitCodes:
    """The Alive beat is the unit's ExecStartPost, so it fires on any exit 0. The quiet
    no-PRs skip is the healthy steady state and keeps beating.
    """

    def test_an_empty_backlog_skip_is_clean(self, tmp_path) -> None:
        host = _FakeHost(prs=[])

        assert renovate_agent.main(_tools(host), _cfg(tmp_path)) == 0
        assert host.posts == []
        # The quiet skip posts nothing, so only this flush delivers an outage's queue.
        assert host.flushed == [f"{tmp_path}/state/discord-spool"]
        (rec,) = _records(tmp_path)
        assert rec["result"] == "skipped" and rec["reason"]

    def test_a_skip_clears_what_a_killed_run_left_in_the_exchange(
        self, tmp_path
    ) -> None:
        """A run killed after its session ends leaves its files; the next tick removes them."""
        for name in (
            "out/session.out",
            "out/transcript.jsonl",
            "requests/1-8828-land.json",
        ):
            left = tmp_path / "exchange" / name
            left.parent.mkdir(parents=True, exist_ok=True)
            left.write_text("left by a killed run")

        assert renovate_agent.main(_tools(_FakeHost(prs=[])), _cfg(tmp_path)) == 0

        assert [p for p in (tmp_path / "exchange").rglob("*") if p.is_file()] == []


class TestTranscript:
    """The session's home is a tmpfs, so the transcript the runner keeps is the only copy."""

    def test_a_run_keeps_the_transcript_and_deletes_what_the_session_wrote(
        self, tmp_path
    ) -> None:
        exchange = tmp_path / "exchange"
        host = _FakeHost(prs=[1], transcript='{"type":"user"}\n', out=exchange / "out")

        renovate_agent.main(_tools(host), _cfg(tmp_path))

        (kept,) = (tmp_path / "state" / renovate_agent.TRANSCRIPTS_DIR).iterdir()
        assert kept.read_text() == '{"type":"user"}\n'
        assert str(kept) in host.posts[-1]
        # Nothing the session owned survives into the next run.
        assert not (exchange / "out").exists()
        assert not (exchange / "requests").exists()
