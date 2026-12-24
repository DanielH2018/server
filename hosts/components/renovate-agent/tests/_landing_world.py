"""One tick's landings on a clock that only `sleep` moves, for the tests of the runner's retries.

`World` plays GitHub, Renovate, homelab-checkout-sync and systemd. `carry` nominates #71 and then
#80 and drives `run_requests.carry_out` through it.
"""

import json
import os

import agent_toolbox
import branch_rebuild
import checkout_wait
import host_lib
import run_requests
from ci_verdict import CI_GATE_NAME

OLD, NEW = "a" * 40, "b" * 40
# The primary checkout before its sync, the commit the lander says it needs, and a later one.
BEFORE, NEEDED, LATER = "1" * 40, "2" * 40, "3" * 40
STALE = f"{agent_toolbox.STALE}{OLD}: VERDICT: refused (master changed 1 path(s))"
BEHIND = f"{agent_toolbox.BEHIND}{NEEDED} at {OLD}: VERDICT: refused (older code)"
SETTLED = "VERDICT: settled (PR #71)"
HOUR = 3600.0


def soak(state, creator="renovate[bot]"):
    context = branch_rebuild.SOAK_CONTEXT
    return {"context": context, "state": state, "creator": {"login": creator}}


def files(version):
    patch = f"@@ -1 +1 @@\n-FROM x:1.1\n+FROM x:{version}"
    return [{"filename": "Dockerfile.j2", "status": "modified", "patch": patch}]


PASSED = (soak("success"),)


class World:
    """#71 is at `OLD` until Renovate, once asked, pushes `NEW`, whose CI ends later.

    `verdicts` holds #71's verdict line for each lander start, and `others` holds #80's; a PR with
    none left settles. `pushed_at` and `ci_at` count from the tick of Renovate's box. The primary
    checkout is at `BEFORE` until a sync moves it to `synced_to` at `synced_at`; `parked` is the
    reason its sync refuses.
    """

    def __init__(
        self,
        verdicts=(STALE,),
        others=(),
        pushed_at=120.0,
        ci_at=600.0,
        ci="success",
        soak=PASSED,
        old_soak=PASSED,
        changed=None,
        state="OPEN",
        readable=True,
        tick_rc=0,
        synced_at=600.0,
        synced_to=NEEDED,
        parked="",
        head=OLD,
    ):
        self.now, self.tick_rc = 0.0, tick_rc
        self.verdicts = {71: list(verdicts), 80: list(others)}
        self.pushed_at, self.ci_at, self.ci, self.soak = pushed_at, ci_at, ci, soak
        self.state, self.readable, self.old_soak = state, readable, old_soak
        self.changed = files("1.2") if changed is None else changed
        self.synced_at, self.synced_to, self.parked = synced_at, synced_to, parked
        self.head, self.ticked = head, []
        self.started, self.starts, self.verdict = [], [], {}

    def sleep(self, seconds):
        assert seconds > 0
        self.now += seconds

    def read(self, path):
        if path == checkout_wait.PROM:
            sha = self.synced_to if self.now >= self.synced_at else BEFORE
            lines = [f'homelab_checkout_head_info{{sha="{sha}"}} 1']
            if self.parked:
                refused = f'homelab_checkout_sync_refused{{reason="{self.parked}"}} 1'
                lines.append(refused)
            return "\n".join(lines) + "\n"
        return self.verdict[os.path.basename(path)]

    def _since_tick(self):
        return self.now - self.ticked[0] if self.ticked else -1.0

    def _view(self, pr):
        view = {"state": "OPEN", "headRefOid": OLD, "baseRefName": "master"}
        if pr == "80":
            return view
        rebuilt = self._since_tick() >= self.pushed_at
        return view | {"state": self.state, "headRefOid": NEW if rebuilt else self.head}

    def _api(self, path):
        if path == f"repos/o/r/compare/master...{OLD}":
            return {"files": files("1.2")}
        if path == f"repos/o/r/compare/master...{NEW}":
            return {"files": self.changed}
        if path.startswith(f"repos/o/r/compare/{NEEDED}..."):
            return {"status": "ahead" if LATER in path else "behind"}
        if path == f"repos/o/r/commits/{OLD}/statuses?per_page=100":
            return list(self.old_soak)
        if path == f"repos/o/r/commits/{NEW}/statuses?per_page=100":
            return list(self.soak)
        assert path.startswith(f"repos/o/r/commits/{NEW}/check-runs?check_name=prek")
        gate = {"name": CI_GATE_NAME, "status": "in_progress", "conclusion": None}
        if self._since_tick() >= self.ci_at:
            gate |= {"status": "completed", "conclusion": self.ci}
        return {"check_runs": [gate]}

    def run(self, argv, cwd=None, timeout=120, stdin_text=None):
        if argv[:2] == ["systemctl", "start"]:
            pr = int(argv[2].split("@")[1].split(".")[0])
            self.started.append(pr)
            self.starts.append(self.now)
            left = self.verdicts[pr]
            self.verdict[f"{pr}.verdict"] = (left.pop(0) if left else SETTLED) + "\n"
            return 0, ""
        if argv[:2] == ["systemctl", "show"]:
            return 0, "Result=success\nExecMainStatus=0\n"
        if argv[1:] == ["scripts/dev/renovate_rebase.py", "71"]:
            self.ticked.append(self.now)
            return self.tick_rc, "PR #71: said"
        if not self.readable:
            return 1, "HTTP 502"
        if argv[:2] == ["gh", "api"]:
            return 0, json.dumps(self._api(argv[2]))
        assert argv[:3] == ["gh", "pr", "view"]
        return 0, json.dumps(self._view(argv[3]))


def carry(tmp_path, world, deadline=18 * HOUR, refresh=False):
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
