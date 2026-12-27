"""Doubles for fanout_lib.transport.Tools. Underscore-prefixed so it is not a script candidate."""

import subprocess
from dataclasses import dataclass, field

from dev.fanout_lib.account import OWN
from dev.fanout_lib.branch_pr import BranchPrs
from dev.fanout_lib.transport import Tools
from dev.findings_lib.issue_model import Issue, IssueState

OPERATOR_CHECKOUT = "/home/ubuntu/server"


def as_operator(text: str) -> str:
    """`text` with this run's server checkout written as the operator's `/home/ubuntu/server`.

    A command the fan-out builds names `OWN.checkout`, which is the checkout the suite runs
    in (a CI runner's, for one). The tests spell their expectations against the operator's path,
    so each normalises the command here instead of repeating the derivation in every assertion.
    """
    return text.replace(OWN.checkout, OPERATOR_CHECKOUT)


HOST_KEY = (
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    " ubuntu@fake-host"
)
REGISTERED_KEYS = frozenset({" ".join(HOST_KEY.split()[:2])})


def host_reply(held: int = 1, high: int = 12 * 1024**3, key: str = HOST_KEY) -> str:
    """The seven-line host read, with `held` of `high` bytes on both cgroup planes."""
    return f"{held}\n{high}\n{held}\n{high}\n0\n33554432\n{key}\n"


HEADROOM = host_reply()


@dataclass
class FakeRun:
    """Answers run(host, command) from a table, records every call.

    Attributes:
        answers: per-host answer, used once `answers_by_call` is exhausted.
        answers_by_call: per-call answers, consumed in host-call order before falling back to
            `answers`. A `findings` call is not a host call and takes no entry. An entry that is a `BaseException` instance is raised instead of
            returned, so a test can script a `subprocess.TimeoutExpired` on a given call.
        calls: every call made, in order.
        issue_fetches: every `(number, repo)` issue fetch `fake_tools` answered.
        comments: every `(number, body, repo)` issue comment, each answered as posted.
    """

    answers: dict[str, subprocess.CompletedProcess] = field(default_factory=dict)
    answers_by_call: list[subprocess.CompletedProcess | BaseException] = field(
        default_factory=list
    )
    calls: list[tuple[str, str, str | None]] = field(default_factory=list)
    issue_fetches: list[tuple[int, str]] = field(default_factory=list)
    comments: list[tuple[int, str, str]] = field(default_factory=list)

    @property
    def host_calls(self) -> list[tuple[str, str, str | None]]:
        """`calls` without the `findings` ones, for a test that counts ssh and local calls."""
        return [call for call in self.calls if call[0] != "findings"]

    def __call__(self, host, command, timeout, stdin=None):
        self.calls.append((host, command, stdin))
        call_index = len(self.host_calls) - 1
        if call_index < len(self.answers_by_call):
            answer = self.answers_by_call[call_index]
            if isinstance(answer, BaseException):
                raise answer
            return answer
        if host in self.answers:
            return self.answers[host]
        return subprocess.CompletedProcess(
            [host], 255, stdout="", stderr="ssh: connect: refused"
        )


def fake_tools(
    answers=None,
    issues=None,
    issue_errors=None,
    signing_keys=None,
    signing_error=None,
    merged_prs=None,
    branch_prs=None,
    open_prs=(),
    continued_prs=None,
    findings_exit=0,
    refused_claims=(),
    head="worktree-orch",
    multiplexed=False,
    landings=0,
    tracked=(),
    agent_hosts=(),
) -> tuple[Tools, FakeRun]:
    """Build a Tools whose boundaries answer from tables, plus the FakeRun behind it.

    Args:
        answers: per-host answer for `run`, as `FakeRun.answers`.
        issues: the issues `gh_issue` returns, looked up by number.
        issue_errors: exceptions `gh_issue` raises instead, keyed by issue number — a fetch
            that fails part-way through a run is what the hoisted fetch has to survive.
        signing_keys: the normalized signing keys GitHub verifies for the account; defaults
            to the one HOST_KEY is, so a test that says nothing about signing passes the gate.
        signing_error: an exception `signing_keys` raises instead, for the refusal path.
        merged_prs: branch -> merged PR url, the forge answer `merged_pr` gives. A branch
            absent from it reads as "no merged PR", which is also what a failed `gh` call
            reads as in the real thing.
        branch_prs: branch -> the open PR urls GitHub holds for it, newest first, or a
            `BranchPrs` to name merged ones. A branch absent from it has none; an entry of
            None is a read that failed.
        open_prs: the head branches of the repo's open PRs, or a mapping of each to the
            files its PR changes, as `open_pr_files` answers; None is a read that failed.
        continued_prs: branch -> the `OpenPr` `open_pr` answers for it, or a str for a read
            that failed. A branch absent from it has no open PR.
        findings_exit: the exit status every `findings.py` call returns. Each call is recorded
            in the FakeRun's `calls` under the pseudo-host `findings`.
        refused_claims: issue numbers whose `claim` exits 3 instead, refused.
        head: what `head_branch` answers, or an exception it raises instead.
        multiplexed: what `multiplexed` answers; True lifts the per-run ssh budget.
        landings: how many landings `landings` reports in flight, or an exception it raises
            instead. The default of none keeps every launch test off deploy-ui.
        tracked: the tracked files an issue's cited paths resolve against, so no test reads
            this checkout's index.
        agent_hosts: the hosts whose ordinary batches run as the agent user.

    Returns:
        The Tools and the FakeRun it holds, so a test can script and read the calls.
    """
    run = FakeRun(answers or {})
    table = {i.number: i for i in (issues or [])}
    errors = issue_errors or {}

    def gh_issue(number: int, repo: str = "DanielH2018/server"):
        run.issue_fetches.append((number, repo))
        if number in errors:
            raise errors[number]
        return table[number]

    def keys():
        if signing_error is not None:
            raise signing_error
        return frozenset(REGISTERED_KEYS if signing_keys is None else signing_keys)

    prs = merged_prs or {}

    def merged_pr(branch: str, repo: str = "DanielH2018/server") -> str:
        return prs.get(branch, "")

    held = branch_prs or {}

    def branch_pr_urls(branch: str, repo: str = "DanielH2018/server"):
        prs = held.get(branch, [])
        return BranchPrs(open=tuple(prs)) if isinstance(prs, list) else prs

    def findings(argv: list[str]) -> subprocess.CompletedProcess:
        run.calls.append(("findings", " ".join(argv), None))
        if argv[0] == "claim" and any(str(n) in argv[1:] for n in refused_claims):
            return subprocess.CompletedProcess(
                argv, 3, stdout=f"#{argv[1]} refused: held by `other`\n", stderr=""
            )
        return subprocess.CompletedProcess(argv, findings_exit, stdout="", stderr="")

    def open_pr_files(repo: str, complete=()) -> dict[str, frozenset[str]] | None:
        if open_prs is None:
            return None
        edited = open_prs if isinstance(open_prs, dict) else dict.fromkeys(open_prs, ())
        return {branch: frozenset(files) for branch, files in edited.items()}

    def open_pr(branch: str, repo: str):
        return (continued_prs or {}).get(branch)

    def head_branch() -> str:
        if isinstance(head, BaseException):
            raise head
        return head

    def default_ref(checkout: str) -> str:
        return "origin/main"

    def landings_in_flight() -> int:
        if isinstance(landings, BaseException):
            raise landings
        return landings

    return Tools(
        run=run,
        gh_issue=gh_issue,
        signing_keys=keys,
        merged_pr=merged_pr,
        branch_prs=branch_pr_urls,
        earlier_prs=lambda *_: [],
        open_pr_files=open_pr_files,
        open_pr=open_pr,
        findings=findings,
        default_ref=default_ref,
        head_branch=head_branch,
        comment=lambda number, body, repo: (
            run.comments.append((number, body, repo)) is None
        ),
        # Unmultiplexed, so the per-run ssh budget the launch tests pin still binds.
        multiplexed=lambda: multiplexed,
        landings=landings_in_flight,
        tracked=lambda: frozenset(tracked),
        agent_hosts=agent_hosts,
    ), run


def ok(stdout: str) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(["x"], 0, stdout=stdout, stderr="")


def labelled_issue(number: int, title: str, *labels: str, body: str = "") -> Issue:
    """An open issue, labelled `claude` unless ``labels`` say; its body defaults to `body <title>`."""
    names = frozenset(labels or ("claude",))
    text = body or f"body {title}"
    return Issue(number, title, IssueState.OPEN, body=text, labels=names)
