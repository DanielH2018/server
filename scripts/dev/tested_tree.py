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

A pull-request run asks a second question, `prove-head`: whether the PR's head carries such a
record at all, for any tree. The run of a landing batch records one on the head of each PR it
tested stacked on master, and that PR's own run then skips as master's does. It does not
compare trees, because the tree a pull-request run would check out is the one GitHub built at
the PR's last push, not the one the batch tested. The landing compares them before it merges,
and master's run compares them again after (`docs/deploy/ci/ci-throughput.md`).

The run of a landing batch writes those records with `record-batch`. The batch's pull request
names its members by number, and anyone who can open a pull request could name a head and a
tree of their choosing. So the command takes numbers only: it reads each member's head from
GitHub, stacks the heads on the run's base itself (`lib/tree_stack.py`), and records a tree
on a head only when the last stacked tree is the tree the run tested. One member that is not
an open pull request from a branch of this repository means no member is recorded.

A batch whose landing started its run before its turn is stacked on the batch ahead of it,
and its body names that batch's pull requests on a `Stacked on:` line (`land_lib/batch.py`).
The command stacks those heads on the run's base first, open or merged, and records nothing
on them: their own run did. A member's recorded tree then holds the batch ahead, so it
matches the member's squash merge only once that batch has merged.

It fails safe in every direction: any error, any missing status and any mismatch answers
`proven=false`, and the run then sweeps in full. `record-batch` records nothing on any
error. Each command exits 0 in all of those cases, so a broken lookup never turns a run red
by itself.

A push whose tree is not proven gets a second answer from `prove`: `base`, the newest
ancestor whose CI gate passed (`green_base`). The run's `pytest` legs select the modules the
diff from that base can affect, where they would otherwise run every module. `base` is empty
when the tree is proven, when no ancestor in reach is green and on `prove-head`.

`prove` and `prove-head` write `proven=true|false` and `base=<sha or nothing>` to the file
named by $GITHUB_OUTPUT when that variable is set. Every command prints its answer with the
reason.

Run: python3 scripts/dev/tested_tree.py prove --repo OWNER/NAME --sha SHA --tree TREE
     python3 scripts/dev/tested_tree.py prove-head --repo OWNER/NAME --head SHA
     python3 scripts/dev/tested_tree.py record-batch --repo OWNER/NAME --base SHA \
         --tested-tree TREE --run-url URL      # reads the batch's body from $BATCH_BODY
"""

import json
import os
import re
import subprocess
import sys
import urllib.request
from collections.abc import Callable, Sequence
from pathlib import Path

from lib.cli_help import ArgumentParser
from lib.git import git
from lib.json_types import JsonValue, as_list, as_object, as_object_list
from lib.tree_stack import Conflict, stack

from lib import host_modules  # noqa: F401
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
_FETCH_TIMEOUT_S = 120

Get = Callable[[str], JsonValue]
Post = Callable[[str, dict[str, str]], None]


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
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return "", f"the lookup failed: {type(exc).__name__}: {exc}"


MAX_BASE_WALK = 10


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
        listed = get(f"repos/{repo}/commits?sha={sha}&per_page={MAX_BASE_WALK + 1}")
        first_parent = {
            _sha(commit, "commit"): _sha(as_list(parents, "parents")[0], "parent")
            for commit in as_object_list(listed, "commits")
            if (parents := commit.get("parents"))
        }
        ancestor = first_parent.get(sha)
        for behind in range(1, MAX_BASE_WALK + 1):
            if ancestor is None or not _OBJECT_ID.fullmatch(ancestor):
                return (
                    "",
                    f"the commit listing ends {behind - 1} commit(s) behind {sha[:8]}",
                )
            path = f"repos/{repo}/commits/{ancestor}/check-runs?per_page=100"
            page = as_object(get(path), "check-runs")
            runs = parse_check_runs(as_object_list(page["check_runs"], "check_runs"))
            if ci_verdict(runs, {CI_GATE_NAME}) is CIVerdict.PASS:
                return ancestor, f"{ancestor[:8]} is green, {behind} commit(s) back"
            ancestor = first_parent.get(ancestor)
        return "", f"no green ancestor within {MAX_BASE_WALK} commits of {sha[:8]}"
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        IndexError,
    ) as exc:
        return "", f"the lookup failed: {type(exc).__name__}: {exc}"


def head_is_proven(get: Get, repo: str, head: str) -> tuple[bool, str]:
    """Whether a green run of this repository's CI recorded a tested tree on `head`.

    `get` maps an API path to its decoded JSON and raises on any failure. Returns the answer
    and the reason, which the pull-request run prints.
    """
    if not _OBJECT_ID.fullmatch(head):
        return False, "the PR head is unreadable"
    try:
        statuses = get(f"repos/{repo}/commits/{head}/statuses?per_page=100")
        for status in parse_commit_statuses(as_object_list(statuses, "statuses")):
            if _is_recorded_run(status, repo, None):
                tree = status.description
                return (
                    True,
                    f"PR head {head[:8]} carries a green run on tree {tree[:8]}",
                )
        return (
            False,
            f"no green {CONTEXT} status from this repository's CI on {head[:8]}",
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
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


def record_batch(
    get: Get,
    post: Post,
    repo: str,
    members: list[int],
    base: str,
    tested: str,
    run_url: str,
    cwd: str | Path = ".",
    stacked_on: Sequence[int] = (),
) -> str:
    """Record the tree a batch's run tested for each member, on the member's head.

    `get` maps an API path to its decoded JSON, and `post` sends one JSON body to an API
    path; both raise on any failure. The repository at `cwd` must hold `base`, and its
    `origin` must serve the heads of the members and of `stacked_on`.

    Every member is recorded, or none when the batch cannot be read, stacked or matched to
    the tested tree. A write GitHub refuses partway leaves the earlier records, and each of
    them is true.

    Args:
        stacked_on: The pull requests of the batch this one was stacked on. Their heads are
            stacked on `base` before the members', and get no record.

    Returns:
        What was recorded, or why nothing was.
    """
    if not members:
        return "nothing: the pull request's body names no batch members"
    numbers = [*stacked_on, *members]
    try:
        heads = []
        for number in numbers:
            head = _head(get, repo, number, merged_counts=number in stacked_on)
            if head is None:
                return (
                    f"nothing: #{number} is not an open pull request from a branch of "
                    "this repository"
                )
            heads.append(head)
        git("fetch", "--no-tags", "origin", *heads, cwd=cwd, timeout=_FETCH_TIMEOUT_S)
        stacked = stack(cwd, base, heads)
        last = stacked[-1][1]
        if last != tested:
            return (
                f"nothing: the members stack to tree {last[:8]}, and the run tested "
                f"{tested[:8]}"
            )
        heads, stacked = heads[len(stacked_on) :], stacked[len(stacked_on) :]
        for head, (_, tree) in zip(heads, stacked, strict=True):
            status = {"state": "success", "context": CONTEXT, "description": tree}
            post(f"repos/{repo}/statuses/{head}", {**status, "target_url": run_url})
    except Conflict as conflict:
        return (
            f"nothing: #{numbers[conflict.index]} does not merge onto the run's base "
            "and the pull requests before it"
        )
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        subprocess.SubprocessError,
    ) as exc:
        return f"recording failed: {type(exc).__name__}: {exc}"
    named = (f"#{n} {head[:8]}" for n, head in zip(members, heads, strict=True))
    return "recorded " + ", ".join(named)


def _request(
    token: str, path: str, body: dict[str, str] | None
) -> urllib.request.Request:
    return urllib.request.Request(
        f"https://api.github.com/{path}",
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "tested-tree",
        },
    )


def _api_post(token: str) -> Post:
    def post(path: str, body: dict[str, str]) -> None:
        with urllib.request.urlopen(_request(token, path, body), timeout=_TIMEOUT_S):
            pass

    return post


def _api_get(token: str) -> Get:
    def get(path: str) -> JsonValue:
        request = _request(token, path, None)
        with urllib.request.urlopen(request, timeout=_TIMEOUT_S) as response:
            return json.load(response)

    return get


def main(
    argv: list[str] | None = None, get: Get | None = None, post: Post | None = None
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
    batch = sub.add_parser(
        "record-batch",
        help="record what a landing batch's run tested, on each member's head",
    )
    batch.add_argument("--repo", required=True, help="OWNER/NAME")
    batch.add_argument("--base", required=True, help="the commit the run merged onto")
    batch.add_argument("--tested-tree", required=True, help="the tree the run tested")
    batch.add_argument("--run-url", required=True, help="this run's page")
    args = parser.parse_args(argv)

    token = os.environ.get("GITHUB_TOKEN", "")
    if get is None:
        get = _api_get(token)
    if args.command == "record-batch":
        body = os.environ.get(BODY_ENV, "")
        told = record_batch(
            get,
            post or _api_post(token),
            args.repo,
            batch_members(body),
            args.base,
            args.tested_tree,
            args.run_url,
            stacked_on=batch_stacked_on(body),
        )
        print(told)
        return 0
    base = ""
    if args.command == "prove":
        run, reason = tested_run(get, args.repo, args.sha, args.tree)
        proven = bool(run)
        if not proven:
            base, base_reason = green_base(get, args.repo, args.sha)
            reason = f"{reason}; {base_reason}"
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
