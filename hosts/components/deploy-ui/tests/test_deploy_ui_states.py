"""The landing queue the daemon serves, from what land_lib's own `--status` read prints.

The stubbed `land.sh --status` runs `land_lib.land_status.read` over state records that
land_lib's own record writer wrote, so the daemon parses its owner's real output.
"""

import json
import subprocess
from collections.abc import Callable
from dataclasses import asdict, dataclass

import pytest
from deploy_tools.land_lib import line, land_status
from deploy_tools.land_lib.core.landing_state import State
from deploy_tools.land_lib.transitions import CHECKS, Transitions

from lib.exit_codes import USAGE_ERROR

import deploy_ui
from deploy_ui_lib import deploy_ui_states as states

NOW = 1_764_300_000.0


@dataclass
class _Tools:
    """The `Boundaries` of a landing on `host`, whose clock reads `t`."""

    host: str
    line: Callable[..., str] | None
    t: float = 0.0

    def now(self) -> float:
        return self.t

    def logger(self, _text: str, /) -> None:
        pass

    def hostname(self) -> str:
        return self.host


def _landing(directory, pr, host, entered):
    """A landing on `host` that entered each `(state, at)` in turn, through `Transitions`."""
    tools = _Tools(host, line.here(directory))
    writer = Transitions(pr, tools)
    for state, at in entered:
        tools.t = at
        writer.enter(state)
    return writer


class StatusRun:
    """`subprocess.run` that answers `land.sh --status` from land_lib's read of `lock_dir`.

    Attributes:
        calls: how many `--status` reads ran.
        fails: an exit code to answer the read with instead, or 0.
        stderr: what the read prints on stderr when it fails.
        ps: what `ps` prints.
    """

    def __init__(self, lock_dir) -> None:
        self.lock_dir, self.calls, self.fails, self.ps = lock_dir, 0, 0, ""
        self.stderr = "no /proc/locks"

    def __call__(self, argv, **_kw) -> subprocess.CompletedProcess:
        if argv[0] == "ps":
            return subprocess.CompletedProcess(argv, 0, self.ps, "")
        if tuple(argv) != states.STATUS:
            return subprocess.CompletedProcess(
                argv, 0, "[]" if argv[0] == "gh" else "", ""
            )
        self.calls += 1
        if self.fails:
            return subprocess.CompletedProcess(argv, self.fails, "", self.stderr)
        found = land_status.read(self.lock_dir, "daniel-box", NOW)
        return subprocess.CompletedProcess(argv, 0, json.dumps(asdict(found)), "")


@pytest.fixture
def lock_dir(tmp_path):
    (tmp_path / "run_lock").mkdir()
    return tmp_path / "run_lock"


@pytest.fixture
def records(lock_dir):
    return lock_dir / line.DIR.name


@pytest.fixture
def clock():
    return {"now": NOW}


@pytest.fixture
def app(tmp_path, lock_dir, clock):
    (tmp_path / "proc_locks").write_text("")
    cfg = deploy_ui.Config(
        repo=tmp_path,
        state_dir=tmp_path / "logs",
        bind="127.0.0.1",
        port=0,
        tree_lock=tmp_path / "tree.lock",
        proc_locks=tmp_path / "proc_locks",
        cli_log_dir=tmp_path / "cli",
    )
    return deploy_ui.App(cfg, run=StatusRun(lock_dir), now=lambda: clock["now"])


def _inflight(app) -> dict:
    return json.loads(app.get("/api/inflight")[1])


def test_inflight_serves_the_status_reads_landings_with_their_time_in_state_is_clean(
    app, records
):
    # fact: docs/deploy/landing/deploy-page.md#Landing queue
    holder = _landing(
        records,
        "101",
        "daniel-box",
        [(State.QUEUED, NOW - 300), (State.HOLDING, NOW - 200)],
    )
    holder.progress(4, 11, CHECKS)
    _landing(records, "202", "daniel-box", [(State.QUEUED, NOW - 60)])
    got = _inflight(app)
    assert [
        (r["pr"], r["label"], r["queue"], r["position"], r["in_state_s"])
        for r in got["landings"]
    ] == [
        ("101", "Holding the turn", "turn", None, 200),
        ("202", "Queued", "waiting", 1, 60),
    ]
    assert got["landings"][0]["progress"] == {"done": 4, "total": 11, "what": CHECKS}
    assert got["turn"]["slots"]["of"] == 6
    assert [s["name"] for s in got["stages"]] == [
        name for name, _ in land_status.STAGES
    ]


def test_only_the_stage_a_landing_with_a_verdict_is_in_reads_as_not_live_is_clean(app):
    # fact: docs/deploy/landing/deploy-page.md#Landing queue
    stages = _inflight(app)["stages"]
    ended = [
        s["name"] for s in stages if State.VERDICT in {x["state"] for x in s["states"]}
    ]
    assert [s["name"] for s in stages if not s["live"]] == ended
    assert len(ended) == 1


def test_one_status_read_answers_every_panel_within_its_cache_is_clean(app):
    # fact: docs/deploy/landing/deploy-page.md#Landing queue
    _inflight(app)
    app.change_view.changes()
    app.get("/api/landings")
    assert app.run.calls == 1


def test_a_read_older_than_its_cache_runs_again_is_flagged():
    calls = []
    reader = states.StatusReader(lambda *_a, **_k: calls.append(1) or "{}", 0)
    reader()
    reader()
    assert len(calls) == 2


def test_a_cached_read_still_counts_each_landings_time_in_state_is_clean(
    app, records, clock
):
    # fact: docs/deploy/landing/deploy-page.md#Landing queue
    _landing(records, "7", "daniel-box", [(State.QUEUED, NOW - 10)])
    assert _inflight(app)["landings"][0]["in_state_s"] == 10
    clock["now"] = NOW + 3
    assert _inflight(app)["landings"][0]["in_state_s"] == 13
    assert app.run.calls == 1


def test_a_failed_status_read_is_named_and_leaves_the_runs_up_is_flagged(app):
    # fact: docs/deploy/landing/deploy-page.md#Landing queue
    app.run.fails = 1
    app.run.ps = " 4321     1   125 /x/python3 scripts/deploy_tools/land.py --pr 1543\n"
    got = _inflight(app)
    assert "land.sh exited 1: no /proc/locks" in got["landings_unavailable"]
    assert (got["landings"], got["turn"], got["stages"]) == ([], None, [])
    assert [(r["pid"], r["kind"], r["pr"]) for r in got["runs"]] == [
        (4321, "land", "1543")
    ]


USAGE = "usage: land.sh [-h] (--pr PR | --regate PR) [--since SINCE]\nland.sh: error: unrecognized arguments: --status"


@pytest.mark.parametrize(
    ("rc", "stderr", "lags"),
    [
        (USAGE_ERROR, USAGE, True),
        (1, USAGE, False),
        (USAGE_ERROR, "no /proc/locks", False),
    ],
)
def test_a_checkout_without_the_status_verb_is_named_lagging_not_unavailable_is_flagged(
    app, rc, stderr, lags
):
    # fact: docs/deploy/landing/deploy-page.md#Landing queue
    app.run.fails, app.run.stderr = rc, stderr
    got = _inflight(app)
    assert ("homelab-checkout-sync" in got["landings_lagging"]) is lags
    assert (got["landings_unavailable"] == "") is lags
    assert (got["landings"], got["turn"]) == ([], None)


def test_a_status_from_a_checkout_older_than_the_daemon_reads_and_keeps_every_flag_is_clean(
    lock_dir, records
):
    # fact: docs/deploy/landing/deploy-page.md#Landing queue
    # fact: hosts/components/deploy-ui/CLAUDE.md#Rules for editing the daemon and the page
    _landing(records, "1", "daniel-box", [(State.MERGED, NOW - 60)]).end("ci-red")
    _landing(records, "2", "daniel-box", [(State.QUEUED, NOW - 30)])
    printed = asdict(land_status.read(lock_dir, "daniel-box", NOW))
    del printed["regraded_by"], printed["soak_causes"], printed["ended"][0]["merged_at"]
    del printed["landings"][0]["bulk"]
    for action in printed["next"].values():
        del action["promotion"], action["by_hand"]
    found = states.StatusReader(lambda *_a, **_k: json.dumps(printed), 5)()
    assert (found.unavailable, found.lagging, found.regraded_by) == ("", "", {})
    assert found.soak_causes == frozenset()
    assert not any(a.promotion or a.by_hand for a in found.next_actions.values())
    assert [r.merged_at for r in found.ended] == [None]
    assert [(r.pr, r.bulk) for r in found.landings] == [("2", False)]


def test_output_that_is_not_a_status_is_named_not_shown_empty_is_flagged():
    reader = states.StatusReader(lambda *_a, **_k: '{"landings": 3}', 5)
    found = reader()
    assert found.unavailable.startswith("land.sh --status printed no status")
    assert found.turn is None


def test_the_inflight_read_names_the_pr_of_each_landing_that_ended_in_the_last_hour_is_clean(
    app, records
):
    # fact: docs/deploy/landing/deploy-page.md#Landing queue
    for pr, verdict, ended in (
        ("1", "settled", NOW - 60),
        ("2", "unhealthy", NOW - 30),
        ("3", "settled", NOW - states.ENDED_SHOWN_S - 1),
    ):
        _landing(records, pr, "daniel-box", [(State.QUEUED, ended - 10)])
        Transitions(pr, _Tools("daniel-box", line.here(records), ended)).end(verdict)
    assert _inflight(app)["ended_prs"] == ["2", "1"]
