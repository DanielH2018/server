#!/usr/bin/env python3
"""Say whether a CI run would test a tree that a green PR run already tested.

A squash merge usually lands the tree that the PR's own run checked: the PR run checks out
`refs/pull/N/merge`, and the squash commit has the same tree whenever master did not move under
the PR. The PR run's `prek` gate records that tree on the PR head commit as a commit status with
context `ci/tested-tree`, success state and the tree id as its description. The status counts
only when the Actions token created it and its `target_url` is one of this repository's Actions
runs. This script is the reader. The push run of ci.yml calls it first, and every other job
skips when it answers `proven=true`.

A PR run whose `pytest` legs ran a selection of the test modules records the tree the same
way. The push run would diff the same tree against the same base with the same table, so its
own selection would be the one the PR run already ran (`docs/deploy/ci/ci-throughput.md`).

A recorded tree alone does not prove a push. The PR run tested what its diff from its base can
affect, so whatever a red base broke was outside that diff. A push is proven only when its
first parent's gate also passed, or has not failed and the parent is itself proven by this
rule (`push_is_proven`). The second arm serves a landing batch, whose members reach master
within a minute of each other, before the run of any of them has finished.

A pull-request run asks a second question, `prove-head`: whether the PR's head carries such a
record at all, for any tree. The run of a landing batch records one on the head of each PR it
tested stacked on master, and that PR's own run then skips as master's does. It does not
compare trees, because the tree a pull-request run would check out is the one GitHub built at
the PR's last push, not the one the batch tested. The landing compares them before it merges,
and master's run compares them again after (`docs/deploy/ci/ci-throughput.md`).

`prove-check` asks the same of one check that the gate does not cover, by its check-run name.
The required checks outside the gate (`flux-deletion-drill`, `renovate config validator` and
`pull + boot changed images`) ran on the batch's pull request beside the gate, on the same tip.
The record on the member's head names the batch's run, that run names the tip, and the check
passes on the member when it was green there. While it is still running there, the command
waits for it, because the member's own run would start the same work from the beginning.

The run of a landing batch computes those records with `stack-batch`, in a job that runs
beside the tests, and the run's gate posts them once every job has passed. The batch's pull
request names its members by number, and anyone who can open a pull request could name a head
and a tree of their choosing. So the command takes numbers only: it reads each member's head
from GitHub, stacks the heads on the run's base itself (`lib/tree_stack.py`), and answers a
record for a head only when the last stacked tree is the tree the run tested. One member that
is not an open pull request from a branch of this repository means no member gets a record.

A batch whose landing started its run before its turn is stacked on the batch ahead of it,
and its body names that batch's pull requests on a `Stacked on:` line (`land_lib/batch_stack.py`).
The command stacks those heads on the run's base first, open or merged, and answers no record
for them: their own run recorded one. A member's recorded tree then holds the batch ahead, so
it matches the member's squash merge only once that batch has merged.

It fails safe in every direction: any error, any missing status and any mismatch answers
`proven=false`, and the run then sweeps in full. `stack-batch` answers no record on any
error. Each command exits 0 in all of those cases, so a broken lookup never turns a run red
by itself.

A push that is not proven gets a second answer from `prove`: `base`, the newest
ancestor whose CI gate passed (`green_base`). The run's `pytest` legs select the modules the
diff from that base can affect, where they would otherwise run every module, and the host
package job renders its packages at that base. `base` is empty when the push is proven, when no
ancestor in reach is green, on `prove-head` and on `prove-check`.

`prove`, `prove-head` and `prove-check` write `proven=true|false` and `base=<sha or nothing>` to the file
named by $GITHUB_OUTPUT when that variable is set. `stack-batch` writes
`records=<number>:<head>:<tree> ...` there, empty when it answers none. Every command prints
its answer with the reason.

Run: python3 scripts/dev/tested_tree.py prove --repo OWNER/NAME --sha SHA --tree TREE
     python3 scripts/dev/tested_tree.py prove-head --repo OWNER/NAME --head SHA
     python3 scripts/dev/tested_tree.py prove-check --repo OWNER/NAME --head SHA --check NAME
     python3 scripts/dev/tested_tree.py stack-batch --repo OWNER/NAME --base SHA \
         --tested-tree TREE      # reads the batch's body from $BATCH_BODY
"""

import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator, Sequence
from functools import cache
from pathlib import Path
from typing import NamedTuple

from lib.cli_help import ArgumentParser
from lib.git import git
from lib.json_types import JsonObject, JsonValue, as_object, as_object_list
from lib.time_limit import time_limit
from lib.tree_stack import Conflict, stack

from lib import host_modules
from ci_verdict import (
    CI_GATE_NAME,
    CIVerdict,
    CommitStatus,
    ci_verdict,
    parse_check_runs,
    parse_commit_statuses,
)

CONTEXT = "ci/tested-tree"

CREATOR = "github-actions[bot]"

# A body is free text, so it travels as data and never in a command line.
BODY_ENV = "BATCH_BODY"
# The line of that body that names the batch's members, as the landing writes it.
_MEMBERS = re.compile(r"^Members:((?:[ \t]+#[0-9]+)+)[ \t]*\r?$", re.MULTILINE)
# The line that names the pull requests of the batch this one was stacked on, if it was.
_STACKED_ON = re.compile(r"^Stacked on:((?:[ \t]+#[0-9]+)+)[ \t]*\r?$", re.MULTILINE)
# A landing batch holds up to six pull requests (`queue_machine.MAX_STACKED`).
MAX_MEMBERS = 6

_OBJECT_ID = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")
_TIMEOUT_S = 20
_FETCH_TIMEOUT_S = 30
# How long `prove-check` waits for the batch's own check to end, and how often it asks. The
# longest of them, the full deletion drill, runs about five minutes and starts with the batch.
CHECK_WAIT_S = 300
CHECK_POLL_S = 10
# All of `stack-batch`, whose step ci.yml kills at 60 s, before the script can say why.
STACK_BUDGET_S = 40

Get = Callable[[str], JsonValue]
# What a failed `Get` or an answer of the wrong shape raises.
_BAD_LOOKUP = (OSError, ValueError, KeyError, TypeError, AttributeError)


class Record(NamedTuple):
    """The tree a batch's run tested for one member, which the gate records on its head."""

    number: int
    head: str
    tree: str


def _sha(entry: JsonValue, what: str) -> str:
    """The `sha` field of the JSON object `entry`, or ValueError naming `what`."""
    sha = as_object(entry, what)["sha"]
    if not isinstance(sha, str):
        raise ValueError(
            f"{what}.sha: expected a JSON string, got {type(sha).__name__}"
        )
    return sha


def _is_recorded_run(status: CommitStatus, repo: str, tree: str | None) -> bool:
    """Whether `status` is the green record this repository's CI wrote for `tree`.

    With `tree` None, a record for any tree counts.
    """
    return (
        status.context == CONTEXT
        and status.state == "success"
        and _OBJECT_ID.fullmatch(status.description) is not None
        and tree in (None, status.description)
        and status.creator == CREATOR
        and re.fullmatch(
            rf"https://github\.com/{re.escape(repo)}/actions/runs/\d+",
            status.target_url,
        )
        is not None
    )


def tested_run(get: Get, repo: str, sha: str, tree: str) -> tuple[str, str]:
    """The green run that recorded `tree` on the head of the PR that `sha` squash-merged.

    `get` maps an API path to its decoded JSON and raises on any failure. Returns the run's
    URL and the reason, which the push run prints. The URL is empty when no run recorded the
    tree, and the tree is then not proven.
    """
    if not (_OBJECT_ID.fullmatch(sha) and _OBJECT_ID.fullmatch(tree)):
        return "", "the commit or its tree id is unreadable"
    try:
        pulls = as_object_list(get(f"repos/{repo}/commits/{sha}/pulls"), "pulls")
        # Only a PR this commit IS the merge of counts; a PR that merely contains it tested another
        # tree.
        heads = [
            _sha(p["head"], "pull.head")
            for p in pulls
            if p.get("merge_commit_sha") == sha
        ]
        if not heads:
            return "", "no pull request merged as this commit"
        for head in heads:
            statuses = get(f"repos/{repo}/commits/{head}/statuses?per_page=100")
            for status in parse_commit_statuses(as_object_list(statuses, "statuses")):
                if _is_recorded_run(status, repo, tree):
                    return (
                        status.target_url,
                        f"PR head {head[:8]} recorded a green run on tree {tree[:8]}",
                    )
        return (
            "",
            f"no green {CONTEXT} status from this repository's CI on the PR head carries tree {tree[:8]}",
        )
    except _BAD_LOOKUP as exc:
        return "", f"the lookup failed: {type(exc).__name__}: {exc}"


MAX_BASE_WALK = 10


class Commit(NamedTuple):
    """One entry of the commit listing. `parent` is its first parent, `""` for a root."""

    sha: str
    tree: str
    parent: str

    @classmethod
    def parse(cls, entry: JsonObject) -> Commit:
        """The commit `entry` lists, or ValueError or KeyError when it is malformed."""
        parents = as_object_list(entry["parents"], "parents")
        return cls(
            _sha(entry, "commit"),
            _sha(as_object(entry["commit"], "commit.commit")["tree"], "commit.tree"),
            _sha(parents[0], "parent") if parents else "",
        )


def _ancestors(get: Get, repo: str, sha: str) -> Iterator[tuple[Commit, CIVerdict]]:
    """The first-parent ancestors of `sha`, newest first, each with its CI gate's verdict.

    Yields at most `MAX_BASE_WALK`, and reads an ancestor's check-runs only when the caller
    asks for that ancestor. `get` maps an API path to its decoded JSON and raises on any
    failure, which reaches the caller.

    Raises:
        ValueError: the listing is malformed, or it ends before the walk does.
    """
    listed = get(f"repos/{repo}/commits?sha={sha}&per_page={MAX_BASE_WALK + 1}")
    commits = {
        commit.sha: commit
        for commit in map(Commit.parse, as_object_list(listed, "commits"))
    }
    for behind in range(MAX_BASE_WALK):
        ancestor = commits.get(commits[sha].parent) if sha in commits else None
        if ancestor is None or not _OBJECT_ID.fullmatch(ancestor.sha):
            raise ValueError(f"the commit listing ends {behind} commit(s) back")
        sha = ancestor.sha
        path = f"repos/{repo}/commits/{sha}/check-runs?per_page=100"
        page = as_object(get(path), "check-runs")
        runs = parse_check_runs(as_object_list(page["check_runs"], "check_runs"))
        yield ancestor, ci_verdict(runs, {CI_GATE_NAME})


def push_is_proven(get: Get, repo: str, sha: str, tree: str) -> tuple[bool, str]:
    """Whether green runs tested everything on master up to `sha`, whose tree is `tree`.

    The tree must be recorded (`tested_run`), and the first parent must be good: its gate
    passed, or its gate has not failed and this rule proves the parent too. A parent whose
    gate failed proves nothing, because the run that recorded `tree` took its tests from the
    diff against that parent.

    `get` maps an API path to its decoded JSON and raises on any failure. Returns the answer
    and the reason. A failed lookup, or no green ancestor within `MAX_BASE_WALK` commits,
    answers False.
    """
    run, recorded = tested_run(get, repo, sha, tree)
    if not run:
        return False, recorded
    walked = []
    try:
        for ancestor, gate in _ancestors(get, repo, sha):
            walked.append(ancestor.sha[:8])
            if gate is CIVerdict.PASS:
                return True, f"{recorded}, and its ancestor {walked[-1]} is green"
            if gate is CIVerdict.FAIL:
                why = f"the gate of {walked[-1]} failed"
            else:
                run, why = tested_run(get, repo, ancestor.sha, ancestor.tree)
                if run:
                    continue
                why = f"{walked[-1]} is unfinished and {why}"
            return False, f"{recorded}, but its parent {walked[0]} is not proven: {why}"
        return False, (
            f"{recorded}, but its parent {walked[0]} is not proven: no green ancestor "
            f"within {MAX_BASE_WALK} commits"
        )
    except _BAD_LOOKUP as exc:
        return False, (
            f"{recorded}, but the lookup of its parents failed: {type(exc).__name__}: {exc}"
        )


def green_base(get: Get, repo: str, sha: str) -> tuple[str, str]:
    """The newest first-parent ancestor of `sha` whose CI gate passed, for a push to diff against.

    A push run that selects its test modules needs a base on which every module passed.
    The pushed commit's parent does not qualify while its own run is red or unfinished: a
    selection against it would leave out whatever the parent broke. Diffing from the newest
    green ancestor puts every change since back in the diff.

    `get` maps an API path to its decoded JSON and raises on any failure. Returns the
    ancestor and the reason, or `""` and the reason when no ancestor within
    `MAX_BASE_WALK` commits is green or the lookup fails, and the run then sweeps in full.
    """
    if not _OBJECT_ID.fullmatch(sha):
        return "", "the commit id is unreadable"
    try:
        for behind, (ancestor, gate) in enumerate(_ancestors(get, repo, sha), start=1):
            if gate is CIVerdict.PASS:
                return (
                    ancestor.sha,
                    f"{ancestor.sha[:8]} is green, {behind} commit(s) back",
                )
        return "", f"no green ancestor within {MAX_BASE_WALK} commits of {sha[:8]}"
    except _BAD_LOOKUP as exc:
        return "", f"the lookup failed: {type(exc).__name__}: {exc}"


def _head_record(get: Get, repo: str, head: str) -> tuple[CommitStatus | None, str]:
    """The green record this repository's CI wrote on `head` for any tree, and the reason."""
    if not _OBJECT_ID.fullmatch(head):
        return None, "the PR head is unreadable"
    statuses = get(f"repos/{repo}/commits/{head}/statuses?per_page=100")
    for status in parse_commit_statuses(as_object_list(statuses, "statuses")):
        if _is_recorded_run(status, repo, None):
            tree = status.description
            return status, f"PR head {head[:8]} carries a green run on tree {tree[:8]}"
    return None, f"no green {CONTEXT} status from this repository's CI on {head[:8]}"


def head_is_proven(get: Get, repo: str, head: str) -> tuple[bool, str]:
    """Whether a green run of this repository's CI recorded a tested tree on `head`.

    `get` maps an API path to its decoded JSON and raises on any failure. Returns the answer
    and the reason, which the pull-request run prints.
    """
    try:
        record, reason = _head_record(get, repo, head)
        return record is not None, reason
    except _BAD_LOOKUP as exc:
        return False, f"the lookup failed: {type(exc).__name__}: {exc}"


def check_is_proven(
    get: Get,
    repo: str,
    head: str,
    check: str,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[bool, str]:
    """Whether the batch that recorded a tree on `head` passed the check named `check`.

    The record names the batch's CI run, and `check` ran beside it on the same tip. While it
    is unfinished there, this polls for up to `CHECK_WAIT_S`.

    A record that `head`'s own run wrote proves nothing here: the check on that commit is
    the one that is asking.

    `get` maps an API path to its decoded JSON and raises on any failure. Returns the answer
    and the reason.
    """
    try:
        record, reason = _head_record(get, repo, head)
        if record is None:
            return False, reason
        run_id = record.target_url.rsplit("/", 1)[1]
        run = as_object(get(f"repos/{repo}/actions/runs/{run_id}"), "run")
        tip = run["head_sha"]
        if not isinstance(tip, str) or not _OBJECT_ID.fullmatch(tip):
            return False, f"run {run_id} names no commit"
        if tip == head:
            return False, f"{head[:8]} was tested by its own run, not by a batch's"
        name = urllib.parse.quote(check, safe="")
        path = f"repos/{repo}/commits/{tip}/check-runs?check_name={name}&per_page=100"
        waited = 0
        while True:
            page = as_object(get(path), "check-runs")
            runs = parse_check_runs(as_object_list(page["check_runs"], "check_runs"))
            ended = {r.conclusion for r in runs if r.name == check}
            if ended == {"success"}:
                return True, f"`{check}` passed on the batch's tip {tip[:8]}"
            if None not in ended or waited >= CHECK_WAIT_S:
                break
            sleep(CHECK_POLL_S)
            waited += CHECK_POLL_S
        found = ", ".join(sorted(c or "unfinished" for c in ended)) or "absent"
        return False, f"`{check}` is {found} on the batch's tip {tip[:8]}"
    except _BAD_LOOKUP as exc:
        return False, f"the lookup failed: {type(exc).__name__}: {exc}"


def _numbers(body: str, line: re.Pattern[str]) -> list[int]:
    lines = line.findall(body)
    if len(lines) != 1:
        return []
    numbers = [int(number) for number in re.findall(r"[0-9]+", lines[0])]
    if len(set(numbers)) != len(numbers) or len(numbers) > MAX_MEMBERS:
        return []
    return numbers


def batch_members(body: str) -> list[int]:
    """The pull-request numbers a batch's body names, in order; empty when it names none.

    A body with two `Members:` lines, a repeated number or more than `MAX_MEMBERS` numbers
    names none: the gate records only for a batch it can read one way.
    """
    return _numbers(body, _MEMBERS)


def batch_stacked_on(body: str) -> list[int]:
    """The pull requests of the batch that a batch's body says it was stacked on, in order.

    Empty for a batch stacked on master, and for a line the gate cannot read one way, as
    `batch_members` reads its own. The members then stack to another tree than the run
    tested, and nothing is recorded.
    """
    return _numbers(body, _STACKED_ON)


def _head(get: Get, repo: str, number: int, merged_counts: bool) -> str | None:
    """The head of pull request `number`, or None when the batch may not stack it.

    It must come from a branch of this repository, and be open, or merged when
    `merged_counts`.
    """
    pull = as_object(get(f"repos/{repo}/pulls/{number}"), "pull")
    head = as_object(pull["head"], "pull.head")
    source = as_object(head["repo"], "pull.head.repo")
    stackable = pull["state"] == "open" or (merged_counts and pull["merged"] is True)
    if not stackable or source["full_name"] != repo:
        return None
    return _sha(head, "pull.head")


def stack_batch(
    get: Get,
    repo: str,
    members: list[int],
    base: str,
    tested: str,
    cwd: str | Path = ".",
    stacked_on: Sequence[int] = (),
) -> tuple[list[Record], str]:
    """The tree a batch's run tested for each member, to record on the member's head.

    `get` maps an API path to its decoded JSON, and raises on any failure. The repository at
    `cwd` must hold `base`, and its `origin` must serve the heads of the members and of
    `stacked_on`.

    Every member gets a record, or none does when the batch cannot be read, stacked or
    matched to the tested tree.

    Args:
        stacked_on: The pull requests of the batch this one was stacked on. Their heads are
            stacked on `base` before the members', and get no record.

    Returns:
        The members' records in order, and what they hold or why there are none.
    """
    if not members:
        return [], "nothing: the pull request's body names no batch members"
    numbers = [*stacked_on, *members]
    try:
        heads = []
        for number in numbers:
            head = _head(get, repo, number, merged_counts=number in stacked_on)
            if head is None:
                return [], (
                    f"nothing: #{number} is not an open pull request from a branch of "
                    "this repository"
                )
            heads.append(head)
        git("fetch", "--no-tags", "origin", *heads, cwd=cwd, timeout=_FETCH_TIMEOUT_S)
        stacked = stack(cwd, base, heads)
    except Conflict as conflict:
        return [], (
            f"nothing: #{numbers[conflict.index]} does not merge onto the run's base "
            "and the pull requests before it"
        )
    except (*_BAD_LOOKUP, subprocess.SubprocessError) as exc:
        return [], f"stacking failed: {type(exc).__name__}: {exc}"
    last = stacked[-1][1]
    if last != tested:
        return [], (
            f"nothing: the members stack to tree {last[:8]}, and the run tested "
            f"{tested[:8]}"
        )
    own = zip(
        members, heads[len(stacked_on) :], stacked[len(stacked_on) :], strict=True
    )
    records = [Record(number, head, tree) for number, head, (_, tree) in own]
    return records, "stacked " + ", ".join(f"#{r.number} {r.head[:8]}" for r in records)


def _api_get(token: str) -> Get:
    def get(path: str) -> JsonValue:
        request = urllib.request.Request(
            f"https://api.github.com/{path}",
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {token}",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "tested-tree",
            },
        )
        with urllib.request.urlopen(request, timeout=_TIMEOUT_S) as response:
            return json.load(response)

    return get


def main(
    argv: list[str] | None = None,
    get: Get | None = None,
    budget_s: int = STACK_BUDGET_S,
) -> int:
    parser = ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    prove = sub.add_parser("prove", help="answer proven=true|false for one push")
    prove.add_argument("--repo", required=True, help="OWNER/NAME")
    prove.add_argument("--sha", required=True, help="the pushed commit")
    prove.add_argument("--tree", required=True, help="the pushed commit's tree id")
    prove_head = sub.add_parser(
        "prove-head", help="answer proven=true|false for one pull-request run"
    )
    prove_head.add_argument("--repo", required=True, help="OWNER/NAME")
    prove_head.add_argument("--head", required=True, help="the PR's head commit")
    prove_check = sub.add_parser(
        "prove-check",
        help="answer proven=true|false for one check outside the gate, by its batch's run",
    )
    prove_check.add_argument("--repo", required=True, help="OWNER/NAME")
    prove_check.add_argument("--head", required=True, help="the PR's head commit")
    prove_check.add_argument("--check", required=True, help="the check-run's name")
    batch = sub.add_parser(
        "stack-batch",
        help="answer the tree a landing batch's run tested for each member's head",
    )
    batch.add_argument("--repo", required=True, help="OWNER/NAME")
    batch.add_argument("--base", required=True, help="the commit the run merged onto")
    batch.add_argument("--tested-tree", required=True, help="the tree the run tested")
    args = parser.parse_args(argv)

    if get is None:
        get = _api_get(os.environ.get("GITHUB_TOKEN", ""))
    if args.command == "stack-batch":
        body = os.environ.get(BODY_ENV, "")
        with time_limit(budget_s):
            records, told = stack_batch(
                get,
                args.repo,
                batch_members(body),
                args.base,
                args.tested_tree,
                stacked_on=batch_stacked_on(body),
            )
        answers = ["records=" + " ".join(f"{n}:{h}:{t}" for n, h, t in records)]
        print(told)
    else:
        base = ""
        if args.command == "prove":
            # Both walks read the same ancestors, and one answer each keeps them agreeing.
            get = cache(get)
            proven, reason = push_is_proven(get, args.repo, args.sha, args.tree)
            if not proven:
                base, base_reason = green_base(get, args.repo, args.sha)
                reason = f"{reason}; {base_reason}"
        elif args.command == "prove-check":
            proven, reason = check_is_proven(get, args.repo, args.head, args.check)
        else:
            proven, reason = head_is_proven(get, args.repo, args.head)
        answers = [f"proven={'true' if proven else 'false'}", f"base={base}"]
        print(f"{' '.join(answers)}: {reason}")
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write("".join(f"{answer}\n" for answer in answers))
    return 0


if __name__ == "__main__":
    sys.exit(main())
