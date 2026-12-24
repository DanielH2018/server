"""A landing refused for a stale base is retried once, on a head Renovate rebuilt.

`_World` plays GitHub, Renovate and systemd on one clock that only `sleep` moves, and `carry_out`
is driven through it, so these read what the runner starts and what it records.

Run: uv run pytest hosts/components/renovate-agent/tests/test_branch_rebuild.py
"""

import json
import os

import agent_toolbox
import branch_rebuild
import host_lib
import pytest
import run_requests
from ci_verdict import CI_GATE_NAME

OLD, NEW = "a" * 40, "b" * 40
STALE = f"{agent_toolbox.STALE}{OLD}: VERDICT: refused (master changed 1 path(s))"
SETTLED = "VERDICT: settled (PR #71)"
HOUR = 3600.0


def _soak(state, creator="renovate[bot]"):
    context = branch_rebuild.SOAK_CONTEXT
    return {"context": context, "state": state, "creator": {"login": creator}}


def _files(version):
    patch = f"@@ -1 +1 @@\n-FROM x:1.1\n+FROM x:{version}"
    return [{"filename": "Dockerfile.j2", "status": "modified", "patch": patch}]


PASSED = (_soak("success"),)
UNSOAKED = "has no passed renovate/stability-days"
OTHER_UPDATE = "is not the update the session nominated"


class _World:
    """#71 is refused as stale at `OLD`; Renovate pushes `NEW` and its CI ends later.

    `verdicts` holds #71's verdict line for each lander start; every other PR settles.
    """

    def __init__(
        self,
        verdicts=(STALE, SETTLED),
        pushed_at=120.0,
        ci_at=600.0,
        ci="success",
        soak=PASSED,
        old_soak=PASSED,
        files=None,
        state="OPEN",
        readable=True,
        tick_rc=0,
    ):
        self.now, self.verdicts, self.tick_rc = 0.0, list(verdicts), tick_rc
        self.pushed_at, self.ci_at, self.ci, self.soak = pushed_at, ci_at, ci, soak
        self.state, self.readable, self.old_soak = state, readable, old_soak
        self.files = _files("1.2") if files is None else files
        self.started, self.ticks, self.verdict = [], 0, {}

    def sleep(self, seconds):
        assert seconds > 0
        self.now += seconds

    def read(self, path):
        return self.verdict[os.path.basename(path)]

    def _view(self):
        if self.now < self.pushed_at:
            return {"state": "OPEN", "headRefOid": OLD, "baseRefName": "master"}
        return {"state": self.state, "headRefOid": NEW, "baseRefName": "master"}

    def _api(self, path):
        if path == f"repos/o/r/compare/master...{OLD}":
            return {"files": _files("1.2")}
        if path == f"repos/o/r/compare/master...{NEW}":
            return {"files": self.files}
        if path == f"repos/o/r/commits/{OLD}/statuses?per_page=100":
            return list(self.old_soak)
        if path == f"repos/o/r/commits/{NEW}/statuses?per_page=100":
            return list(self.soak)
        assert path.startswith(f"repos/o/r/commits/{NEW}/check-runs?check_name=prek")
        gate = {"name": CI_GATE_NAME, "status": "in_progress", "conclusion": None}
        if self.now >= self.ci_at:
            gate |= {"status": "completed", "conclusion": self.ci}
        return {"check_runs": [gate]}

    def run(self, argv, cwd=None, timeout=120, stdin_text=None):
        if argv[:2] == ["systemctl", "start"]:
            pr = int(argv[2].split("@")[1].split(".")[0])
            self.started.append(pr)
            line = self.verdicts.pop(0) if pr == 71 else SETTLED
            self.verdict[f"{pr}.verdict"] = line + "\n"
            return 0, ""
        if argv[:2] == ["systemctl", "show"]:
            return 0, "Result=success\nExecMainStatus=0\n"
        if argv[1:] == ["scripts/dev/renovate_rebase.py", "71"]:
            self.ticks += 1
            return self.tick_rc, "PR #71: said"
        if not self.readable:
            return 1, "HTTP 502"
        if argv[:2] == ["gh", "api"]:
            return 0, json.dumps(self._api(argv[2]))
        assert argv[:4] == ["gh", "pr", "view", "71"]
        return 0, json.dumps(self._view())


def _carry(tmp_path, world, deadline=18 * HOUR, refresh=False):
    """Nominate #71 and then #80; the outcomes, and the record of each landing by PR."""
    requests = host_lib.fresh_dir(str(tmp_path), run_requests.REQUESTS_DIR)
    wanted = [("land", 71), ("land", 80)] + ([("refresh", 71)] if refresh else [])
    for place, (action, pr) in enumerate(wanted):
        with open(os.path.join(requests, f"{place}.json"), "w") as f:
            json.dump({"action": action, "pr": pr}, f)
    outcomes = run_requests.carry_out(
        requests,
        {71, 80},
        "o/r",
        "/clone",
        agent_toolbox.AgentTools(run=world.run, read_file=world.read),
        str(tmp_path),
        max_lands=2,
        deadline=deadline,
        session_stopped=False,
        clock=lambda: world.now,
        sleep=world.sleep,
    )
    lines = (tmp_path / run_requests.REQUEST_LOG).read_text().splitlines()
    logged = {r["pr"]: r for r in map(json.loads, lines) if r["action"] == "land"}
    return outcomes, logged


def test_a_stale_pr_lands_on_the_head_renovate_rebuilt(tmp_path):
    world = _World()
    _, logged = _carry(tmp_path, world)
    assert (world.started, world.ticks) == ([71, 71, 80], 1)
    assert world.now >= world.ci_at, "the second landing started before CI had finished"
    assert (logged[71]["done"], logged[71]["retried"]) == (True, True)
    assert logged[71]["detail"] == f"retried after a stale base: {SETTLED}"
    assert logged[80]["retried"] is False


def test_a_pr_that_never_had_a_soak_status_lands_on_its_retry(tmp_path):
    world = _World(old_soak=(), soak=())
    _, logged = _carry(tmp_path, world)
    assert world.started == [71, 71, 80]
    assert (logged[71]["done"], logged[71]["retried"]) == (True, True)


def test_a_second_stale_refusal_is_not_retried_again(tmp_path):
    world = _World(verdicts=(STALE, STALE.replace(OLD, NEW)))
    _, logged = _carry(tmp_path, world)
    assert (world.started, world.ticks) == ([71, 71, 80], 1)
    assert (logged[71]["done"], logged[71]["retried"]) == (False, True)


def test_a_retry_that_fails_after_its_merge_stops_the_run(tmp_path):
    world = _World(verdicts=(STALE, "VERDICT: unhealthy (PR #71)"))
    _, logged = _carry(tmp_path, world)
    assert world.started == [71, 71]
    assert "#71 stopped the run" in logged[80]["detail"]


@pytest.mark.parametrize(
    "change, says",
    [
        ({"pushed_at": 9 * HOUR}, "has not rebuilt the branch after 60 minutes"),
        ({"ci_at": 9 * HOUR}, "CI has not finished on the rebuilt head bbbbbbbb"),
        ({"ci": "failure"}, "CI failed on the rebuilt head bbbbbbbb"),
        ({"soak": ()}, UNSOAKED),
        ({"soak": (_soak("pending"), _soak("success"))}, UNSOAKED),
        ({"soak": (_soak("success", "DanielClaudeBot"),)}, UNSOAKED),
        ({"old_soak": (), "soak": (_soak("pending"),)}, UNSOAKED),
        ({"files": _files("1.3")}, OTHER_UPDATE),
        ({"files": [*_files("1.2"), {"filename": "b"}]}, OTHER_UPDATE),
        ({"state": "MERGED"}, "the PR is MERGED"),
        ({"readable": False}, "unreadable after 60 minutes"),
    ],
)
def test_a_rebuild_that_gives_no_landable_head_starts_no_second_landing(
    tmp_path, change, says
):
    world = _World(**change)
    _, logged = _carry(tmp_path, world)
    assert world.started == [71, 80]
    assert (logged[71]["done"], logged[71]["retried"]) == (False, True)
    assert logged[71]["detail"].startswith("retried after a stale base and refused: ")
    assert says in logged[71]["detail"]


def test_the_wait_ends_at_the_runs_deadline(tmp_path):
    world = _World(ci_at=HOUR)
    _, logged = _carry(tmp_path, world, deadline=900.0)
    assert (world.started, world.now) == ([71], 900.0)
    assert logged[71]["detail"].endswith("after the run's deadline")


def test_a_rebuild_the_script_refuses_is_not_a_retry(tmp_path):
    world = _World(tick_rc=3)
    _, logged = _carry(tmp_path, world)
    assert (world.started, world.now) == ([71, 80], 0.0)
    assert (logged[71]["done"], logged[71]["retried"]) == (False, False)
    assert "not retried: renovate_rebase.py exited 3" in logged[71]["detail"]


def test_a_refresh_request_does_not_rebuild_a_retried_branch_again(tmp_path):
    world = _World(ci="failure")
    outcomes, _ = _carry(tmp_path, world, refresh=True)
    assert world.ticks == 1
    assert "already asked" in outcomes[-1].detail
