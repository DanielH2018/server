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


class TestDecide:
    def test_a_backlog_is_clean(self) -> None:
        gate = al.decide([_pr(1), _pr(2)])
        assert gate.run
        assert "2 open" in gate.reason

    def test_an_empty_backlog_is_flagged_quietly(self) -> None:
        """The steady state must not post — a daily 'nothing to do' trains the channel away."""
        gate = al.decide([])
        assert not gate.run
        assert gate.quiet


class TestParseRun:
    def test_a_clean_result_object_is_clean(self) -> None:
        out = al.parse_run(_result(), 0, False)
        assert out.ok
        assert out.summary == "landed #1"
        assert out.cost_usd == 4.5
        assert out.turns == 30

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

    def test_a_timeout_is_flagged_without_parsing(self) -> None:
        out = al.parse_run(_result(), 0, True)
        assert not out.ok
        assert "timeout" in out.error

    def test_missing_json_is_flagged(self) -> None:
        out = al.parse_run("claude: command not found\n", 127, False)
        assert not out.ok
        assert "no result JSON" in out.error

    def test_denials_are_carried_through(self) -> None:
        """A denied write is the failure the whole design rests on not happening."""
        out = al.parse_run(
            _result(permission_denials=[{"tool_name": "Bash"}]), 0, False
        )
        assert out.denials == ("Bash",)


class TestDelta:
    def test_a_resolved_pr_is_measured(self) -> None:
        moved = al.delta([_pr(1), _pr(2)], [_pr(2)], {1: "MERGED"})
        assert moved.resolved == (1,)
        assert moved.remaining == (2,)

    def test_an_unchanged_set_measures_nothing_resolved(self) -> None:
        moved = al.delta([_pr(1)], [_pr(1)], {})
        assert moved.resolved == ()
        assert moved.remaining == (1,)

    def test_a_pr_closed_without_merging_is_not_resolved(self) -> None:
        moved = al.delta([_pr(1), _pr(2)], [], {1: "MERGED", 2: "CLOSED"})
        assert moved.resolved == (1,)
        assert moved.closed == (2,)

    def test_a_pr_whose_state_was_not_read_is_not_resolved(self) -> None:
        moved = al.delta([_pr(1)], [], {})
        assert moved.resolved == ()
        assert moved.unread == (1,)

    def test_a_pr_opened_during_the_run_is_not_counted_as_remaining(self) -> None:
        moved = al.delta([_pr(1)], [_pr(1), _pr(9)], {})
        assert moved.opened == (9,)
        assert moved.remaining == (1,)


class TestRenderDigest:
    def test_a_run_that_moved_nothing_is_flagged(self) -> None:
        """`is_error: false` means the process ended, not that any PR moved."""
        text, *_ = al.render_digest(
            al.parse_run(_result(result="I reviewed everything carefully."), 0, False),
            al.delta([_pr(1)], [_pr(1)], {}),
            "daniel-box",
            "/var/lib/renovate-agent/last_session.json",
        )
        assert "no Renovate PR changed state" in text
        assert "⚠️" in text

    def test_a_run_that_resolved_a_pr_is_clean(self) -> None:
        text, *_ = al.render_digest(
            al.parse_run(_result(), 0, False),
            al.delta([_pr(1), _pr(2)], [_pr(2)], {1: "MERGED"}),
            "daniel-box",
            "/log",
        )
        assert "resolved #1" in text
        assert "still open: #2" in text

    def test_a_superseded_pr_is_flagged_not_resolved(self) -> None:
        """Closing a `manual —` bump in favour of a hand-off PR lands nothing."""
        text, *_ = al.render_digest(
            al.parse_run(_result(result="superseded #1 with #50"), 0, False),
            al.delta([_pr(1)], [], {1: "CLOSED"}),
            "daniel-box",
            "/log",
        )
        head = text.splitlines()[0]
        assert "resolved" not in head
        assert head.startswith("⚠️")
        assert "closed without merging (superseded or dropped): #1" in text

    def test_an_unread_state_is_flagged_not_resolved(self) -> None:
        text, *_ = al.render_digest(
            al.parse_run(_result(), 0, False),
            al.delta([_pr(1)], [], {}),
            "daniel-box",
            "/log",
        )
        assert "resolved" not in text.splitlines()[0]
        assert "state unreadable: #1" in text

    def test_a_failed_run_leads_with_the_failure(self) -> None:
        text, *_ = al.render_digest(
            al.parse_run("", 0, True),
            al.delta([_pr(1)], [_pr(1)], {}),
            "daniel-box",
            "/log",
        )
        assert text.startswith("🚨")

    def test_denials_reach_the_digest(self) -> None:
        text, *_ = al.render_digest(
            al.parse_run(_result(permission_denials=[{"tool_name": "Edit"}]), 0, False),
            al.delta([_pr(1)], [], {1: "MERGED"}),
            "daniel-box",
            "/log",
        )
        assert "permission denials: Edit" in text

    @pytest.mark.parametrize(
        "summary",
        [
            pytest.param(
                "\n".join(f"{n:02} {'w' * 76}" for n in range(50)), id="4000 characters"
            ),
            pytest.param("@everyone: #1 needs <@123>", id="a mention"),
            pytest.param("x" * 4000, id="an over-long line"),
        ],
    )
    def test_the_whole_summary_arrives_over_messages_that_fit(self, summary) -> None:
        measured, *quoted = al.render_digest(
            al.parse_run(_result(result=summary), 0, False),
            al.delta([_pr(1)], [], {1: "MERGED"}),
            "daniel-box",
            "/log",
        )
        assert "resolved #1" in measured
        assert all(len(m) <= 1850 for m in [measured, *quoted])
        lines = [line for m in quoted for line in m.split("\n")]
        assert all(line.startswith("> ") for line in lines)
        arrived = "".join(line.removeprefix("> ") for line in lines)
        assert arrived == summary.replace("\n", "").replace("@", "@\u200b")

    def test_a_summary_past_three_messages_ends_in_the_truncation_marker(self) -> None:
        messages = al.render_digest(
            al.parse_run(_result(result="word\n" * 2000), 0, False),
            al.delta([_pr(1)], [], {1: "MERGED"}),
            "daniel-box",
            "/log",
        )
        assert len(messages) == 4 and len(messages[-1]) <= 1850
        assert messages[-1].endswith(host_lib.DISCORD_TRUNCATED)

    def test_long_landing_details_leave_the_measured_message_whole_at_its_ends(
        self,
    ) -> None:
        [measured] = al.render_digest(
            al.parse_run(_result(result=""), 0, False),
            al.delta([_pr(1)], [_pr(1)], {}),
            "daniel-box",
            "/log",
            ["#1 " + "x" * 3000],
        )
        assert len(measured) <= 1850
        assert measured.startswith("⚠️") and measured.endswith("transcript: /log")


class TestConfigGuard:
    """`main()` indexes config keys directly, so a missing one must name itself.

    Without the guard the first armed tick dies on a bare `KeyError: 'REPO_DIR'` before any
    Discord post exists to carry the reason.
    """

    def test_a_complete_config_is_clean(self, tmp_path) -> None:
        cfg = tmp_path / "config.env"
        cfg.write_text(
            f"REPO=o/r\nREPO_DIR=/repo\nEXCHANGE_DIR={tmp_path}/x\n"
            f"SESSION_USER=agent\nSTATE_DIR={tmp_path}\n"
        )
        assert renovate_agent.main(_tools(_FakeHost(prs=[])), str(cfg)) == 0

    def test_a_missing_key_is_flagged_by_name(self, tmp_path) -> None:
        cfg = tmp_path / "config.env"
        cfg.write_text("REPO=o/r\n")
        with pytest.raises(RuntimeError, match="REPO_DIR, EXCHANGE_DIR, SESSION_USER"):
            renovate_agent.main(config_path=str(cfg))


class _FakeHost:
    """Answers every process `main()` reaches up to the session unit's end.

    `prs` is what `gh pr list` returns. `transcript`, when set, is what the session unit leaves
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
        if argv[0] == "gh" and "merged" in argv:
            return 0, "[]"
        if argv[0] == "gh":
            return 0, json.dumps(
                [
                    {
                        "number": n,
                        "title": f"Update dep {n}",
                        "url": f"u/{n}",
                        "author": {"login": "app/renovate"},
                        "headRefName": "renovate/dep",
                    }
                    for n in self.prs
                ]
            )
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

    def test_each_state_is_read(self) -> None:
        answers = {"1": '{"state":"MERGED"}', "2": '{"state":"CLOSED"}'}

        def run(argv, cwd=None, timeout=120):
            assert argv[:3] == ["gh", "pr", "view"]
            return 0, answers[argv[3]]

        tools = renovate_agent.AgentTools(run=run)
        assert renovate_agent.pr_states("o/r", [1, 2], tools) == {
            1: "MERGED",
            2: "CLOSED",
        }

    def test_a_failed_lookup_is_left_out(self) -> None:
        tools = renovate_agent.AgentTools(run=lambda argv, **kw: (1, "HTTP 502"))
        assert renovate_agent.pr_states("o/r", [1], tools) == {}


_LISTING = json.dumps(
    [
        {
            "number": 60,
            "title": "r",
            "updatedAt": "2026-09-30T06:00:00Z",
            "author": {"login": "app/renovate"},
            "headRefName": "renovate/dep",
        },
        {
            "number": 50,
            "title": "t",
            "updatedAt": "2026-09-30T06:10:00Z",
            "author": {"login": "me"},
            "headRefName": "renovate/dep",
        },
        {
            "number": 40,
            "title": "o",
            "author": {"login": "someone"},
            "headRefName": "renovate/dep",
        },
    ]
)


def _listing_tools() -> renovate_agent.AgentTools:
    """A gh that answers the repository listing, and refuses the search form."""

    def run(argv, cwd=None, timeout=120):
        assert argv[:3] == ["gh", "pr", "list"]
        assert "--author" not in argv, "--author makes gh read the lagging search index"
        return 0, _LISTING

    return renovate_agent.AgentTools(run=run)


class TestOpenPrs:
    """The Renovate census: every open PR, kept to app/renovate's locally."""

    def test_the_census_keeps_only_renovates_prs(self) -> None:
        prs = renovate_agent.open_prs("o/r", _listing_tools())
        assert prs == [
            al.OpenPR(
                number=60,
                title="r",
                updated_at="2026-09-30T06:00:00Z",
            )
        ]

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
        rec = json.loads(al.run_record(100, "ran", "", moved, outcome))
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
        runs = "\n".join(al.run_record(100, "ran", landed=landed) for landed in lines)
        assert al.unlanded_sessions(runs + "\nnot json\n") == count


class TestSkipExitCodes:
    """The Alive beat is the unit's ExecStartPost, so it fires on any exit 0. The quiet
    no-PRs skip is the healthy steady state and keeps beating.
    """

    def _cfg(self, tmp_path) -> str:
        cfg = tmp_path / "config.env"
        cfg.write_text(
            f"REPO=o/r\nREPO_DIR={tmp_path}\nEXCHANGE_DIR={tmp_path}/exchange\n"
            f"SESSION_USER=agent\nSTATE_DIR={tmp_path}/state\n"
        )
        return str(cfg)

    def test_an_empty_backlog_skip_is_clean(self, tmp_path) -> None:
        host = _FakeHost(prs=[])

        assert renovate_agent.main(_tools(host), self._cfg(tmp_path)) == 0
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

        assert renovate_agent.main(_tools(_FakeHost(prs=[])), self._cfg(tmp_path)) == 0

        assert [p for p in (tmp_path / "exchange").rglob("*") if p.is_file()] == []


class TestTranscript:
    """The session's home is a tmpfs, so the transcript the runner keeps is the only copy."""

    def _cfg(self, tmp_path) -> str:
        cfg = tmp_path / "config.env"
        cfg.write_text(
            f"REPO=o/r\nREPO_DIR={tmp_path}\nEXCHANGE_DIR={tmp_path}/exchange\n"
            f"SESSION_USER=agent\nSTATE_DIR={tmp_path}/state\n"
        )
        return str(cfg)

    def test_a_run_keeps_the_transcript_and_deletes_what_the_session_wrote(
        self, tmp_path
    ) -> None:
        exchange = tmp_path / "exchange"
        host = _FakeHost(prs=[1], transcript='{"type":"user"}\n', out=exchange / "out")

        renovate_agent.main(_tools(host), self._cfg(tmp_path))

        (kept,) = (tmp_path / "state" / renovate_agent.TRANSCRIPTS_DIR).iterdir()
        assert kept.read_text() == '{"type":"user"}\n'
        assert str(kept) in host.posts[-1]
        # Nothing the session owned survives into the next run.
        assert not (exchange / "out").exists()
        assert not (exchange / "requests").exists()

    def test_only_the_newest_transcripts_are_kept(self, tmp_path) -> None:
        state = tmp_path / "state"
        kept = state / renovate_agent.TRANSCRIPTS_DIR
        kept.mkdir(parents=True)
        for ts in range(1, renovate_agent.TRANSCRIPTS_KEPT + 1):
            (kept / f"{ts}.jsonl").write_text("old\n")
        out = tmp_path / "out"
        out.mkdir()
        (out / host_lib.TRANSCRIPT_NAME).write_text("new\n")

        path, size = renovate_agent.keep_run_transcript(str(out), str(state), 1000)

        names = sorted(int(p.stem) for p in kept.iterdir())
        assert names == [*range(2, renovate_agent.TRANSCRIPTS_KEPT + 1), 1000]
        assert (path, size) == (str(kept / "1000.jsonl"), 4)
