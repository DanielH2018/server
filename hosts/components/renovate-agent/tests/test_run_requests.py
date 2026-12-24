"""The runner carries out a session's request files, and refuses the ones it must not read.

Session output is untrusted data. These plant each shape the plan names (a symlink,
a FIFO, a file over the cap, a PR outside the census) in a real directory, and read what the
runner would hand `gh` from `AgentTools.run`.

Run: uv run pytest hosts/components/renovate-agent/tests/test_run_requests.py
"""

import json
import os

import agent_toolbox
import checkout_wait
import host_lib
import pytest
import renovate_agent
import renovate_session
import run_requests
from ci_verdict import CI_GATE_NAME

REPO = "o/r"
CLONE = "/clone"
CENSUS = {71, 80, 81, 82}
NEEDED = "d" * 40
EPOCH = 1_800_000_000.0
SETTLED = "VERDICT: settled (PR #71, abc, tags: , hosts: daniel-box)"


class _Gh:
    """Answers gh and systemctl; a lander start writes `verdicts[pr]` and ends with `results[pr]`.

    A unit that ended in `success` shows status 0 whatever it exited with, as systemd does once
    it has unloaded the unit.
    """

    def __init__(self, rc=0, verdicts=None, results=None):
        self.calls, self.cwds, self.rc = [], [], rc
        self.verdicts, self.results = verdicts or {}, results or {}
        self.written: dict[str, str] = {}

    def read(self, path):
        return self.written.get(os.path.basename(path), "")

    def landed(self):
        return [
            int(a[2].split("@")[1].split(".")[0])
            for a in self.calls
            if a[:2] == ["systemctl", "start"]
        ]

    def __call__(self, argv, cwd=None, timeout=120, stdin_text=None):
        self.calls.append(argv)
        self.cwds.append(cwd)
        if argv[:2] == ["systemctl", "start"]:
            pr = int(argv[2].split("@")[1].split(".")[0])
            self.written[f"{pr}.verdict"] = self.verdicts.get(pr, SETTLED) + "\n"
            return 0, ""
        if argv[:2] == ["systemctl", "show"]:
            pr = int(argv[-1].split("@")[1].split(".")[0])
            result = self.results.get(pr, "success")
            status = 0 if result == "success" else 1
            return 0, f"Result={result}\nExecMainStatus={status}\n"
        if argv[:3] == ["gh", "pr", "view"]:
            return 0, json.dumps({"headRefOid": "c" * 40})
        if argv[:3] == ["gh", "run", "list"]:
            return 0, json.dumps([{"databaseId": 9}])
        return self.rc, ""


def _run(tmp_path, gh=None):
    gh = gh or _Gh()
    requests = host_lib.fresh_dir(str(tmp_path), run_requests.REQUESTS_DIR)
    return requests, gh


def _carry(tmp_path, requests, gh, max_lands=3, deadline=None):
    tools = agent_toolbox.AgentTools(run=gh, read_file=gh.read)
    return run_requests.carry_out(
        requests,
        CENSUS,
        REPO,
        CLONE,
        tools,
        str(tmp_path),
        max_lands=max_lands,
        deadline=EPOCH + 3600 if deadline is None else deadline,
        session_stopped=False,
        clock=lambda: EPOCH,
    )


def _nominate(requests, *prs):
    for place, pr in enumerate(prs, 1):
        _write(requests, f"{place}-{pr}-land.json", {"action": "land", "pr": pr})


def _lander(tmp_path, **kwargs):
    return _Gh(**kwargs)


def _write(requests, name, request):
    with open(os.path.join(requests, name), "w") as f:
        json.dump(request, f)


def test_a_close_and_a_comment_are_carried_out_and_logged(tmp_path):
    requests, gh = _run(tmp_path)
    _write(
        requests,
        "71-close.json",
        {"action": "close", "pr": 71, "body": "Superseded by #80."},
    )
    _write(requests, "80-comment.json", {"action": "comment", "pr": 80, "body": "hi"})
    outcomes = _carry(tmp_path, requests, gh)
    assert [o.done for o in outcomes] == [True, True]
    assert [
        "gh",
        "pr",
        "close",
        "71",
        "--repo",
        REPO,
        "--comment",
        "Superseded by #80.",
    ] in gh.calls
    assert ["gh", "pr", "comment", "80", "--repo", REPO, "--body", "hi"] in gh.calls
    logged = [
        json.loads(line)
        for line in (tmp_path / "requests.jsonl").read_text().splitlines()
    ]
    assert [(r["action"], r["pr"], r["done"]) for r in logged] == [
        ("close", 71, True),
        ("comment", 80, True),
    ]


def test_a_rerun_re_runs_the_failed_runs_at_the_head(tmp_path):
    requests, gh = _run(tmp_path)
    _write(requests, "71-rerun.json", {"action": "rerun", "pr": 71})
    [outcome] = _carry(tmp_path, requests, gh)
    assert outcome.done
    assert ["gh", "run", "rerun", "9", "--failed", "--repo", REPO] in gh.calls


def _plant(requests, shape):
    path = os.path.join(requests, "71-close.json")
    if shape == "symlink":
        target = os.path.join(os.path.dirname(requests), "elsewhere.json")
        with open(target, "w") as f:
            json.dump({"action": "close", "pr": 71}, f)
        os.symlink(target, path)
    elif shape == "fifo":
        os.mkfifo(path)
    elif shape == "oversized":
        with open(path, "w") as f:
            json.dump(
                {"action": "comment", "pr": 71, "body": "x" * 3000, "pad": "y" * 20000},
                f,
            )
    elif shape == "outside the census":
        _write(requests, "71-close.json", {"action": "close", "pr": 99})
    elif shape == "unknown action":
        _write(requests, "71-close.json", {"action": "merge", "pr": 71})


@pytest.mark.parametrize(
    "shape, names",
    [
        ("symlink", "a symlink"),
        ("fifo", "not a regular file"),
        ("oversized", "over 16384 bytes"),
        ("outside the census", "not an open Renovate PR"),
        ("unknown action", "is not one of"),
    ],
)
def test_a_request_the_runner_must_not_trust_is_refused_without_a_gh_call(
    tmp_path, shape, names
):
    requests, gh = _run(tmp_path)
    _plant(requests, shape)
    [outcome] = _carry(tmp_path, requests, gh)
    assert not outcome.done and names in outcome.detail
    assert gh.calls == []


def test_a_leftover_requests_directory_is_set_aside_unread(tmp_path):
    requests, _ = _run(tmp_path)
    _write(requests, "71-close.json", {"action": "close", "pr": 71})
    again = host_lib.fresh_dir(str(tmp_path), run_requests.REQUESTS_DIR)
    assert again == requests and os.listdir(again) == []


@pytest.mark.parametrize(
    "verdict",
    [
        "VERDICT: nothing-to-deploy (PR #71 touched no service)",
        "REFUSED: PR #71 changes estate/",
        "REFUSED: VERDICT: refused (PR #71 — it needs the operator's approval)",
    ],
)
def test_the_next_nomination_lands_after_one_that_ends_well(tmp_path, verdict):
    requests, _ = _run(tmp_path)
    gh = _lander(tmp_path, verdicts={71: verdict})
    _nominate(requests, 71, 80)
    _carry(tmp_path, requests, gh)
    assert gh.landed() == [71, 80]


@pytest.mark.parametrize(
    "verdict, result",
    [
        ("VERDICT: unhealthy (PR #71, health gate red)", "exit-code"),
        (
            "VERDICT: refused (PR #71 is merged, and this landing graded nothing)",
            "exit-code",
        ),
        (SETTLED, "timeout"),
        ("PENDING", "exit-code"),
    ],
)
def test_a_landing_that_does_not_end_well_stops_the_rest(tmp_path, verdict, result):
    requests, _ = _run(tmp_path)
    gh = _lander(tmp_path, verdicts={71: verdict}, results={71: result})
    _nominate(requests, 71, 80)
    outcomes = _carry(tmp_path, requests, gh)
    assert gh.landed() == [71]
    assert "#71 stopped the run" in outcomes[-1].detail


def test_nominations_past_the_cap_are_not_landed(tmp_path):
    requests, _ = _run(tmp_path)
    gh = _lander(tmp_path)
    _nominate(requests, 71, 80, 81)
    outcomes = _carry(tmp_path, requests, gh, max_lands=2)
    assert gh.landed() == [71, 80]
    assert "over the run's 2 landings" in outcomes[-1].detail


def test_a_nomination_for_a_pr_the_run_closed_is_not_landed(tmp_path):
    requests, _ = _run(tmp_path)
    gh = _lander(tmp_path)
    _write(
        requests, "71-close.json", {"action": "close", "pr": 71, "body": "Superseded."}
    )
    _nominate(requests, 71, 80)
    _carry(tmp_path, requests, gh)
    assert gh.landed() == [80]


def test_no_landing_or_refresh_starts_after_the_runs_deadline(tmp_path):
    requests, _ = _run(tmp_path)
    gh = _lander(tmp_path)
    _nominate(requests, 71)
    _write(requests, "80-refresh.json", {"action": "refresh", "pr": 80})
    outcomes = _carry(tmp_path, requests, gh, deadline=EPOCH - 1)
    assert gh.calls == []
    assert ["deadline passed" in o.detail for o in outcomes] == [True, True]


def _rebase(pr):
    return ["/clone/.venv/bin/python", "scripts/dev/renovate_rebase.py", str(pr)]


def test_a_refresh_runs_after_the_landings_and_not_for_a_pr_the_run_took(tmp_path):
    requests, _ = _run(tmp_path)
    gh = _lander(
        tmp_path,
        verdicts={81: "VERDICT: ci-red (master CI failed on abcdef12)"},
        results={81: "exit-code"},
    )
    for pr in (71, 80, 81, 82):
        _write(requests, f"0-{pr}-refresh.json", {"action": "refresh", "pr": pr})
    _write(requests, "0-80-refresh-again.json", {"action": "refresh", "pr": 80})
    _write(requests, "82-close.json", {"action": "close", "pr": 82, "body": ""})
    _nominate(requests, 71, 81)
    outcomes = _carry(tmp_path, requests, gh)
    assert gh.landed() == [71, 81]
    assert [a for a in gh.calls if "renovate_rebase" in a[1]] == [_rebase(80)]
    assert (gh.calls[-1], gh.cwds[-1]) == (_rebase(80), "/clone")
    refreshed = {o.pr: o.done for o in outcomes if o.action == "refresh"}
    assert refreshed == {71: False, 80: True, 81: False, 82: False}


def test_a_refresh_the_script_refuses_is_logged_as_not_done(tmp_path):
    requests, _ = _run(tmp_path)
    _write(requests, "80-refresh.json", {"action": "refresh", "pr": 80})
    _carry(tmp_path, requests, _Gh(rc=3))
    (logged,) = (tmp_path / "requests.jsonl").read_text().splitlines()
    assert json.loads(logged)["done"] is False
    assert "exited 3" in json.loads(logged)["detail"]


# What GitHub's REST API answers about a head that changes what the refused one did, and passed.
REBUILT = {
    "/check-runs?": {
        "check_runs": [
            {"name": CI_GATE_NAME, "status": "completed", "conclusion": "success"}
        ]
    },
    "/statuses?": [
        {
            "context": "renovate/stability-days",
            "state": "success",
            "creator": {"login": "renovate[bot]"},
        }
    ],
    "/compare/": {"files": [{"filename": "f", "patch": "@@ -1 +1 @@\n-a\n+b"}]},
}


class _Tick:
    """Every process one tick reaches: #71 is open until its landing merges it.

    The session writes one request for #71 per entry of `actions` and ends in `session_result`.
    With `census_lost`, the listing of open PRs fails once #71 has merged. The first landing
    writes `refusal`, when given; Renovate has rebuilt the branch, and the primary checkout carries
    `NEEDED`, by the next read.
    """

    def __init__(
        self,
        tmp_path,
        output,
        census_lost=False,
        session_result="success",
        actions=("land",),
        refusal="",
    ):
        self.refused, self.refusal = False, refusal
        self.calls, self.session_result, self.actions = [], session_result, actions
        self.merged, self.posts = False, []
        self.state, self.output = tmp_path / "exchange", output
        self.ctl, self.census_lost = tmp_path / "state", census_lost
        self.config = tmp_path / "config.env"
        self.config.write_text(
            f"REPO=o/r\nREPO_DIR={tmp_path}\nEXCHANGE_DIR={self.state}\nSESSION_USER=agent\n"
            f"STATE_DIR={self.ctl}\n"
        )

    def main(self):
        tools = renovate_agent.AgentTools(
            run=self.run,
            read_file=self.read,
            discord_post=self.discord_post,
            flush_discord_spool=lambda *a, **k: True,
        )
        return renovate_agent.main(tools, str(self.config))

    def record(self):
        (line,) = (self.ctl / renovate_agent.RUNS_FILE).read_text().splitlines()
        return json.loads(line)

    def gauge(self):
        return (self.ctl / renovate_agent.UNLANDED_FILE).read_text().split()[-1]

    def read(self, path):
        if path.endswith("/71.verdict"):
            if self.refused:
                return self.refusal
            return SETTLED + "\n" if self.merged else ""
        if path == checkout_wait.PROM:
            return f'homelab_checkout_head_info{{sha="{NEEDED}"}} 1\n'
        return agent_toolbox.read_file(path)

    def run(self, argv, cwd=None, timeout=120, stdin_text=None):
        if argv[:3] == ["gh", "pr", "list"]:
            if self.merged and self.census_lost:
                return 1, "HTTP 403: API rate limit exceeded"
            prs = (
                []
                if self.merged
                else [
                    {
                        "number": 71,
                        "title": "Update x",
                        "url": "u/71",
                        "author": {"login": "app/renovate"},
                        "headRefName": "renovate/dep",
                    }
                ]
            )
            return 0, json.dumps(prs)
        if argv[:3] == ["gh", "pr", "view"]:
            if self.merged:
                return 0, json.dumps({"state": "MERGED"})
            view = {"state": "OPEN", "headRefOid": "b" * 40, "baseRefName": "master"}
            return 0, json.dumps(view)
        if argv[:2] == ["gh", "api"]:
            (answer,) = [v for k, v in REBUILT.items() if k in argv[2]]
            return 0, json.dumps(answer)
        if argv == ["systemctl", "start", renovate_agent.SESSION_UNIT]:
            for action in self.actions:
                request = {"action": action, "pr": 71, "body": "Superseded."}
                path = self.state / "requests" / f"71-{action}.json"
                path.write_text(json.dumps(request))
            (self.state / "out" / renovate_session.OUTPUT_FILE).write_text(self.output)
            return 0, ""
        if argv[:2] == ["systemctl", "start"]:
            self.refused = bool(self.refusal) and not self.refused
            self.merged = not self.refused
            return 0, ""
        if argv[:2] == ["systemctl", "show"]:
            ours = argv[-1] == renovate_agent.SESSION_UNIT
            result = self.session_result if ours else "success"
            return 0, f"Result={result}\nExecMainStatus={int(result != 'success')}\n"
        self.calls.append(argv)
        return 0, ""

    def discord_post(self, webhook, text, ua, log=None, spool_dir=None):
        self.posts.append(text)
        return True


NOMINATED = json.dumps(
    {"type": "result", "subtype": "success", "result": "Nominated #71."}
)


def test_a_pr_the_session_nominates_lands_and_reaches_the_digest(tmp_path):
    """The after-census runs after the landings, so the headline counts what they merged."""
    tick = _Tick(tmp_path, NOMINATED)
    assert tick.main() == 0
    measured, summary = tick.posts
    assert measured.startswith("✅ renovate-agent resolved #71"), measured
    assert summary == "> Nominated #71."
    assert tick.record()["landed"] == [71]
    assert tick.gauge() == "0"


@pytest.mark.parametrize(
    "refusal, cause",
    [
        (f"{agent_toolbox.STALE}{'a' * 40}: VERDICT: refused (x)\n", "a stale base"),
        (
            f"{agent_toolbox.BEHIND}{NEEDED} at {'b' * 40}: VERDICT: refused (x)\n",
            "stale landing code",
        ),
    ],
)
def test_the_digest_says_a_pr_landed_on_a_retry(tmp_path, refusal, cause):
    tick = _Tick(tmp_path, NOMINATED, refusal=refusal)
    assert tick.main() == 0
    assert f"landed on a retry after {cause}: #71\n" in tick.posts[0]
    assert tick.record()["landed"] == [71]


def test_a_failed_read_after_the_landings_keeps_the_report(tmp_path):
    tick = _Tick(tmp_path, NOMINATED, census_lost=True)
    assert tick.main() == 0
    assert "could not be read after the run, which landed #71" in tick.posts[0]
    record = tick.record()
    assert (record["result"], record["landed"]) == ("ran", [71])
    assert "could not be read" in record["reason"] and "merged" not in record
    assert tick.gauge() == "0"


OVER_BUDGET = json.dumps(
    {
        "type": "result",
        "subtype": "error_max_budget_usd",
        "is_error": True,
        "terminal_reason": "budget_exhausted",
    }
)


@pytest.mark.parametrize(
    "session_result, output",
    [
        pytest.param("timeout", "", id="time limit"),
        pytest.param("exit-code", OVER_BUDGET, id="spend limit"),
        pytest.param("signal", "", id="kill"),
    ],
)
def test_a_stopped_session_lands_nothing_and_its_other_requests_run(
    tmp_path, session_result, output
):
    tick = _Tick(
        tmp_path,
        output,
        session_result=session_result,
        actions=("land", "refresh", "comment"),
    )
    assert tick.main() == 1
    assert not tick.merged
    assert [argv[:4] for argv in tick.calls] == [["gh", "pr", "comment", "71"]]
    assert "#71 not done: the session was stopped" in tick.posts[0]
    lines = (tick.ctl / "requests.jsonl").read_text().splitlines()
    done = {r["action"]: r["done"] for r in map(json.loads, lines)}
    assert done == {"comment": True, "land": False, "refresh": False}


def test_the_journal_line_for_a_request_carries_no_session_text(tmp_path):
    """A file name or a refused value is session text; only fixed words reach the log."""
    requests, _ = _run(tmp_path)
    _write(requests, "x: status=down.json", {"action": "x: status=down", "pr": 71})
    _nominate(requests, 71)
    lines = [
        renovate_agent.request_line(o)
        for o in _carry(tmp_path, requests, _lander(tmp_path))
    ]
    assert lines == ["request refused #0 not done", "request land #71 done"]


@pytest.mark.parametrize("planted", ["file", "directory"])
def test_a_session_file_planted_as_a_symlink_is_refused_not_followed(tmp_path, planted):
    """The session could point its output at the controller's token file; nothing reads it."""
    secret = tmp_path / "secret"
    secret.mkdir()
    (secret / renovate_session.OUTPUT_FILE).write_text("GH_TOKEN=write-sentinel\n")
    exchange = tmp_path / "exchange"
    exchange.mkdir()
    if planted == "file":
        out = host_lib.fresh_dir(str(exchange), "out")
        os.symlink(
            secret / renovate_session.OUTPUT_FILE,
            os.path.join(out, renovate_session.OUTPUT_FILE),
        )
    else:
        os.symlink(secret, exchange / "out")
        out = str(exchange / "out")
    assert renovate_agent.session_output(out) == ""


def test_a_session_result_larger_than_a_request_is_read_whole(tmp_path):
    """A long closing summary is not a hostile file; refusing it reads as a failed session."""
    out = host_lib.fresh_dir(str(tmp_path), "out")
    result = json.dumps({"type": "result", "result": "x" * (64 * 1024)})
    (tmp_path / "out" / renovate_session.OUTPUT_FILE).write_text(result)
    assert renovate_agent.session_output(out) == result


def test_grade_names_what_it_decided():
    end = host_lib.UnitEnd("exit-code", 1)
    graded = run_requests.grade(end, "VERDICT: refused (PR #71 is merged)")
    assert graded.landed is False
    assert graded.go_on is False
    assert graded.detail == "VERDICT: refused (PR #71 is merged)"
