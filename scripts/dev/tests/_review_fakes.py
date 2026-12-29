"""The fake runner and pipeline builder the review pipeline's tests share."""

import json
import subprocess

from deploy_tools.land_lib.detach import batch_log_dir
from deploy_tools.land_lib.ledger import Ledger, result_line
from deploy_tools.land_lib.outcome import Outcome
from dev.fanout_lib.review.base_check import BaseCheck
from dev.fanout_lib.brief import render_brief
from dev.findings_lib.issue_model import Issue, IssueState
from dev.fanout_lib.review.review import Pipeline
from dev.fanout_lib.review.review_ci import awaits_ci
from dev.fanout_lib.target import SERVER_TARGET

PR = "https://github.com/DanielH2018/server/pull/4000"
BRANCH = "worktree-batch-1345"
ISSUES = [
    Issue(
        1345, "Traefik startupProbe has no red-proof", IssueState.OPEN, body="body one"
    )
]
# The fields `own_surface.pr_problems` reads, for a PR the pipeline may land.
LANDABLE = {
    "headRefName": "worktree-fanout-1345",
    "baseRefName": "master",
    "isCrossRepository": False,
    "author": {"login": "DanielH2018"},
    "files": [{"path": "docs/deploy/landing/landing.md"}],
    "body": "",
}
OWN_SURFACE = {**LANDABLE, "files": [{"path": "scripts/deploy_tools/land.sh"}]}


def _landing_output(verdict):
    """`verdict` under the `LAND-RESULT:` line land.sh prints above it, unless it has one."""
    if "LAND-RESULT:" in verdict:
        return verdict
    outcome = Outcome(1, "", verdict.split()[1])
    return f"{result_line(Ledger(pr='4000', t_start=0.0), outcome)}\n{verdict}"


def _report(result="", session="sid-1", structured=None, is_error=False, cost=1.0):
    out = {
        "type": "result",
        "result": result,
        "session_id": session,
        "is_error": is_error,
        "total_cost_usd": cost,
    }
    if structured is not None:
        out["structured_output"] = structured
    return out


def _finding(title, severity="high", confidence=0.9, category="correctness"):
    return {
        "title": title,
        "file": "scripts/x.py",
        "line": 3,
        "severity": severity,
        "confidence": confidence,
        "category": category,
        "detail": "fails on an empty list",
        # The line the delta review quotes; `FakeRunner.tree` holds it at the fix head.
        "evidence": "boom = 1",
    }


def fixed_review(*left, implement=1.0, fix=1.0):
    """The reports up to a delta review that leaves `left` of the review's one finding."""
    return [
        _report(f"Opened {PR}", cost=implement),
        _report(structured={"summary": "", "findings": [_finding("off by one")]}),
        _report(f"Fixed it. {PR}", cost=fix),
        _report(structured={"summary": "", "findings": list(left)}),
    ]


def _record(tmp_path):
    (path,) = (tmp_path / "state").glob("1345-*.json")
    return json.loads(path.read_text())


def _phases(run):
    return [phase for _, _, phase in run.claude]


def _landings(run):
    return [c for c in run.lands if c[0].endswith("land.sh")]


def save_record(tmp_path, **saved):
    """Save `saved` as the record of the batch's earlier unit."""
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    (state / "1345-20261204T000000Z.json").write_text(json.dumps(saved))


def saved_review(tmp_path, head):
    """Save the record of a review that read `head`, unless a run has saved one already."""
    if not list((tmp_path / "state").glob("*")):
        save_record(tmp_path, head=head)


class Killed(BaseException):
    """The unit's end by SIGKILL: no handler in the pipeline catches it."""


def kill_in(pipeline, run, phase):
    """End the unit once the `claude` call of `phase` has done its work, before it returns."""
    inner = pipeline.run

    def killed(argv, stdin):
        calls = len(run.claude)
        done = inner(argv, stdin)
        if len(run.claude) > calls and run.claude[-1][2] == phase:
            raise Killed
        return done

    pipeline.run = killed


def unreadable_head(pipeline, run, after=""):
    """Fail each read of the PR's head, or only those made once the `after` phase ran."""
    inner = pipeline.run

    def unanswered(argv, stdin):
        if argv[-2:] == ["--json", "headRefOid"] and (
            not after or after in _phases(run)
        ):
            return subprocess.CompletedProcess(argv, 1, "", "HTTP 502")
        return inner(argv, stdin)

    pipeline.run = unanswered


def unprefixed(argv):
    """`argv` from its command, past a leading `env K=V ...`.

    `hardened_runs.hardened` puts one before `git`, and `Review._claude` one before `claude`
    carrying the OTEL attributes.
    """
    if argv[0] != "env":
        return argv
    rest = argv[1:]
    while rest and "=" in rest[0]:
        rest = rest[1:]
    return rest


class FakeRunner:
    def __init__(self, worktree, reports, heads=("aaa", "bbb")):
        self.worktree = worktree
        self.reports = list(reports)
        self.heads = list(heads)
        # Every head `git rev-parse HEAD` gave out, and the last one before a `conflict` phase.
        self.given = []
        self.before_conflict = ""
        # Whether the PR's head follows the worktree's; else it is `bbb` whatever that holds.
        self.follows = True
        # False leaves the PR at the implementer's head: the push of a fix was refused.
        self.fix_round_pushed = True
        self.claude = []  # (argv, stdin, phase file at call time)
        self.comments = []
        self.git = []
        self.tree = {"scripts/x.py": "a\nb\nboom = 1\nd\n"}
        # What `git diff --name-only -z` answers: the paths the batch's range changed.
        self.changed_paths = []
        self.lands = []
        # What `gh pr list --head` answers for the batch's branch, and each such call.
        self.branch_prs = [{"url": PR, "number": 4000}]
        self.listed = []
        # Every other `gh` call, argv only; `comments` holds the stdin of the same calls.
        self.gh_calls = []
        self.verdict = "VERDICT: settled (deployed)"
        # The VERDICT lines of the first landings, in order; `verdict` answers the rest.
        self.verdicts = []
        self.land_rc = 0
        self.land_out = ""
        self.waits = [0]
        self.ci_calls = []
        self.ci: list[tuple[int, str]] = [
            (0, "WAIT: passed abcd1234: 20 check runs passed\n")
        ]
        self.rollup = []
        self.job_logs = {}
        self.draft = False
        self.readied = []
        self.ci_runs = [[1]]
        self.fix_pushes = False
        self.failed_runs = []
        self.reruns = []
        self.attempts = [2]
        # Every `gh pr ready`, run-id read and `cc-wait gh-ci` call, in the order they ran.
        self.log = []
        self.pr_fields = {}
        self.pr_fields_fixed: dict | None = None
        # What `git log` of the unread range prints; "" is a range that holds nothing.
        self.unread = "diff --git a/scripts/x.py b/scripts/x.py\n"
        # The files `git merge-tree` names as conflicting with the base; none merges clean.
        self.conflicts = []
        # Whether the `conflict` resume pushed the head it left in the worktree.
        self.resolution_pushed = True
        # Each `findings.py open` call, and the issue number the next one prints.
        self.opened = []
        self.next_issue = 9
        self.pr_body: str | None = "Closes #1345"
        # What a body read answers once a `body-fix` phase ran; None keeps `pr_body`.
        self.pr_body_fixed: str | None = None
        self.pr_edits = []

    def __call__(self, argv, stdin):
        argv = unprefixed(argv)
        if argv[0] == "uv" and "open" in argv:
            self.opened.append(argv)
            number, self.next_issue = self.next_issue, self.next_issue + 1
            out = f"#{number} created  https://github.com/o/r/issues/{number}\n"
            return subprocess.CompletedProcess(argv, 0, out, "")
        if argv[:3] == ["gh", "pr", "view"] and argv[-2:] == ["-q", ".body"]:
            # None stands for a read GitHub refused.
            body = self.pr_body
            if self.pr_body_fixed is not None and any(
                phase == "body-fix" for *_, phase in self.claude
            ):
                body = self.pr_body_fixed
            if body is None:
                return subprocess.CompletedProcess(argv, 1, "", "HTTP 502")
            return subprocess.CompletedProcess(argv, 0, body + "\n", "")
        if argv[:3] == ["gh", "pr", "edit"]:
            self.pr_edits.append(stdin)
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[0] == "git":
            self.git.append(argv[3:])
            if argv[3] == "show":
                path = argv[4].partition(":")[2]
                if path not in self.tree:
                    return subprocess.CompletedProcess(
                        argv, 128, "", "fatal: no such path"
                    )
                return subprocess.CompletedProcess(argv, 0, self.tree[path], "")
            if argv[3] == "merge-tree":
                names = "".join(f"{name}\n" for name in self.conflicts)
                return subprocess.CompletedProcess(
                    argv, 1 if self.conflicts else 0, f"tree0\n{names}", ""
                )
            if "diff" in argv and "--name-only" in argv:
                out = "\0".join(self.changed_paths)
            elif "merge-base" in argv:
                out = "base0"
            elif argv[3] == "log":
                out = self.unread
            elif "symbolic-ref" in argv:
                out = BRANCH
            elif argv[-2:] == ["rev-parse", "HEAD"]:
                out = self.heads.pop(0) if len(self.heads) > 1 else self.heads[0]
                self.given.append(out)
            else:
                out = ""
            return subprocess.CompletedProcess(argv, 0, out + "\n", "")
        if argv[:3] == ["gh", "pr", "list"]:
            self.listed.append(argv)
            return subprocess.CompletedProcess(argv, 0, json.dumps(self.branch_prs), "")
        if argv[:3] == ["gh", "pr", "view"]:
            fixed = any(phase == "ci-fix" for *_, phase in self.claude)
            rebased = any(phase == "conflict" for *_, phase in self.claude)
            fields = self.pr_fields
            if (fixed or rebased) and self.pr_fields_fixed is not None:
                fields = self.pr_fields_fixed
            out = json.dumps(
                {
                    **fields,
                    "statusCheckRollup": self.rollup,
                    "isDraft": self.draft,
                    "headRefOid": self._pr_head(fixed, rebased),
                }
            )
            return subprocess.CompletedProcess(argv, 0, out, "")
        if argv[:3] == ["gh", "run", "rerun"]:
            self.reruns.append(argv)
            self.log.append(("rerun", argv[3]))
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[:2] == ["gh", "api"] and "status=failure" in argv[2]:
            return subprocess.CompletedProcess(
                argv, 0, json.dumps(self.failed_runs), ""
            )
        if argv[:2] == ["gh", "api"] and "/actions/runs/" in argv[2]:
            attempt = (
                self.attempts.pop(0) if len(self.attempts) > 1 else self.attempts[0]
            )
            return subprocess.CompletedProcess(argv, 0, f"{attempt}\n", "")
        if argv[:3] == ["gh", "pr", "ready"]:
            self.readied.append(argv)
            self.log.append(("undo" if "--undo" in argv else "ready",))
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[:2] == ["gh", "api"] and "/actions/workflows/ci.yml/runs" in argv[2]:
            ids = self.ci_runs.pop(0) if len(self.ci_runs) > 1 else self.ci_runs[0]
            self.log.append(("runs", ids))
            return subprocess.CompletedProcess(argv, 0, json.dumps(ids), "")
        if argv[:3] == ["gh", "run", "view"]:
            log = self.job_logs.get(argv[4], "")
            return subprocess.CompletedProcess(argv, 0, log, "")
        if argv[0] == "gh":
            self.gh_calls.append(argv)
            self.comments.append(stdin)
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[0] == "bash":
            return self._landing(argv)
        phase = (self.worktree / ".fanout" / "phase").read_text().strip()
        self.claude.append((argv, stdin, phase))
        if phase == "conflict":
            self.before_conflict = self.given[-1]
        return subprocess.CompletedProcess(argv, 0, json.dumps(self.reports.pop(0)), "")

    def _pr_head(self, fixed, rebased):
        if self.fix_pushes and fixed:
            return "ccc"
        if rebased and self.resolution_pushed:
            return self.heads[-1]
        if not self.follows:
            return "bbb"
        if rebased:
            return self.before_conflict
        if not self.given:
            return self.heads[0]
        return self.given[-1 if self.fix_round_pushed else 0]

    def _landing(self, argv):
        command = argv[argv.index("land") + 1 :]
        if "gh-ci" in command:
            self.ci_calls.append(command)
            self.log.append(("gh-ci",))
            rc, out = self.ci.pop(0) if len(self.ci) > 1 else self.ci[0]
            return subprocess.CompletedProcess(argv, rc, out, "")
        self.lands.append(command)
        if command[0].endswith("land.sh"):
            if self.land_rc == 0:
                logs = batch_log_dir(self.worktree)
                logs.mkdir(parents=True, exist_ok=True)
                log = logs / "land4000-20261010T000000Z.log"
                verdict = self.verdicts.pop(0) if self.verdicts else self.verdict
                log.write_text(f"  waiting for CI\n{_landing_output(verdict)}\n")
            return subprocess.CompletedProcess(
                argv,
                self.land_rc,
                self.land_out,
                "" if self.land_out else "refused: bad body",
            )
        rc = self.waits.pop(0) if len(self.waits) > 1 else self.waits[0]
        return subprocess.CompletedProcess(argv, rc, "", "")


def _pipeline(
    tmp_path,
    reports,
    host="daniel-box",
    heads=("aaa", "bbb"),
    clock=None,
    target=SERVER_TARGET,
    base_check=None,
    sleep=None,
    prove=lambda argv: "",
):
    (tmp_path / ".fanout").mkdir(exist_ok=True)
    brief = render_brief(ISSUES, host, "1345", [], review=True)
    run = FakeRunner(tmp_path, reports, heads)
    run.follows = not awaits_ci(host, target)
    pipeline = Pipeline(
        tmp_path,
        "1345",
        host,
        target,
        brief,
        run=run,
        clock=clock or (lambda: 0.0),
        state_dir=tmp_path / "state",
        base_check=base_check or (lambda *_: BaseCheck()),
        sleep=sleep or (lambda _: None),
        prove=prove,
    )
    return pipeline, run
