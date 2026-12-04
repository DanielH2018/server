"""A model of the repository for the landing-batch tests.

`GitHub` holds the PRs, master, the `queue/` branch and the batch's pull request. It answers
the calls a batch makes and the per-PR reads, and hands every other call to the shared
fakes in `_land_fakes.py`.
"""

import subprocess
from dataclasses import replace
from datetime import UTC, datetime
from itertools import pairwise
from typing import Any

from _land_fakes import Fakes
from deploy_tools.land_lib import batch, batch_ahead, line, pr_json, turn
from deploy_tools.land_lib.core.queue_state import Place
from deploy_tools.land_lib.tools import CiVerdict
from lib.exit_codes import CI_GREEN, CI_PENDING, CI_RED

OWN = "999"
MASTER = "0" * 40
GREEN = (CI_GREEN, "CI green")
# The REST-answerable field lists `Landing.view` is asked for, by the filter it sends.
_REST = {
    pr_json.rest_filter(fields): fields
    for fields in (
        "state,mergeable,headRefOid",
        "isDraft,state,mergeable,headRefOid",
        "isDraft",
        "state,headRefOid",
        "headRefOid",
    )
}


def head_of(pr: str) -> str:
    return f"{int(pr):040x}"


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _tree_id(tree: frozenset[str]) -> str:
    return ",".join(sorted(tree))


def _refused(status: int, message: str) -> subprocess.CalledProcessError:
    return subprocess.CalledProcessError(
        1, "gh", stderr=f"gh: {message} (HTTP {status})"
    )


class GitHub:
    """The repository as a batch reads and changes it."""

    def __init__(
        self,
        tools,
        prs,
        run,
        conflicts=(),
        stack_conflicts=(),
        refuse="",
        crash="",
        unmergeable=(),
        stays_draft=False,
        own_red=(),
    ):
        self._tools = tools
        # Each PR as `gh pr view` shows it, by number.
        self.prs: dict[str, dict[str, Any]] = {
            pr: {
                "state": "OPEN",
                "isDraft": True,
                "mergeable": "MERGEABLE",
                "headRefOid": head_of(pr),
                "title": f"PR {pr}",
                "body": "",
                "reviewDecision": "",
                "baseRefName": "master",
                "isCrossRepository": False,
                "commits": [],
                "mergeCommit": None,
                "files": [{"path": "docs/notes.md"}],
                **over,
            }
            for pr, over in prs.items()
        }
        self.master = MASTER
        self.branches: dict[str, str] = {}
        # Every branch that was ever created, and what was merged into each, in order.
        self.stacked: dict[str, list[str]] = {}
        self.batch_prs: list[dict[str, str]] = []
        self.labels: dict[str, set[str]] = {pr: set() for pr in prs}
        # Every PR that ever carried a label, and every PR converted to draft and back.
        self.ever_labelled: set[str] = set()
        self.full_runs: list[str] = []
        # Each PR's labels at the moment it was marked ready, which is when its run starts.
        self.labels_at_ready: dict[str, set[str]] = {}
        self.merged: list[str] = []
        self._run = list(run)
        # Heads that conflict with master, and heads that conflict only with another PR's head.
        self._conflicts = set(conflicts)
        self._stack_conflicts = set(stack_conflicts)
        self._refuse = refuse
        self._crash = crash
        self._unmergeable = set(unmergeable)
        # Whether an unmergeable PR also refuses the ready flip, and so stays a draft.
        self._stays_draft = stays_draft
        # The PRs whose own run, on their head alone, is red.
        self._own_red = set(own_red)
        self._commits = 0
        # Each commit's tree, as the heads merged into it. A commit not made here is a PR's
        # head, whose tree is that head.
        self.trees: dict[str, frozenset[str]] = {MASTER: frozenset()}
        # Each run in progress, by its id: the seconds since it started and its unfinished jobs.
        self.live_runs: dict[int, tuple[int, Any]] = {}
        # Whether GitHub lists a run for a commit it is asked about.
        self.lists_the_tips_run = True
        # The commit of each run listed as live by its id, and each commit whose run was
        # cancelled, in order.
        self._live_on: dict[int, str] = {}
        self.cancelled: list[str] = []
        # The shared fakes' record of every call the model handed on to them.
        self.calls: list = []

    def _commit(self, parent: str, head: str) -> str:
        self._commits += 1
        commit = f"{self._commits:x}".rjust(40, "c")
        self.trees[commit] = self.tree(parent) | {head}
        return commit

    def tree(self, commit: str) -> frozenset[str]:
        return self.trees.get(commit, frozenset({commit}))

    def tip_of(self, *prs: str) -> str:
        """The tip of a batch of `prs` that another landing stacked on master."""
        tip = self.master
        for pr in prs:
            tip = self._commit(tip, head_of(pr))
        return tip

    def merge_outside(self, *prs: str) -> None:
        """Another landing merges `prs` into master."""
        self.master = self.tip_of(*prs)
        for pr in set(prs) & set(self.prs):
            self.prs[pr]["state"] = "MERGED"

    def _pr_of(self, head: str) -> str | None:
        return next((n for n, p in self.prs.items() if p["headRefOid"] == head), None)

    def gh_json(self, *args, **kwargs):
        if args[:2] == ("pr", "view"):
            fields = args[args.index("--json") + 1].split(",")
            return {field: self.prs[args[2]][field] for field in fields}
        if args[0] != "api":
            return self._tools.gh_json(*args, **kwargs)
        method = args[args.index("-X") + 1] if "-X" in args else "GET"
        path = next(a for a in args[1:] if a.startswith("repos/")).split("/", 3)[-1]
        sent = dict(
            field.split("=", 1) for flag, field in pairwise(args) if flag == "-f"
        )
        if self._refuse == f"{method} {path}":
            raise _refused(502, "Bad Gateway")
        if self._crash == f"{method} {path}":
            raise RuntimeError("a bug in the batch")
        if path.startswith("pulls/") and method == "GET" and "/" not in path[6:]:
            pr = self.prs[path.removeprefix("pulls/")]
            if args[-1] in _REST:
                return {field: pr[field] for field in _REST[args[-1]].split(",")}
            merged = pr["state"] == "MERGED"
            # The REST fields the batch asks for by name.
            return {
                "state": "open" if pr["state"] == "OPEN" else "closed",
                "draft": pr["isDraft"],
                "merged": merged,
                "sha": pr["mergeCommit"]["oid"] if merged else None,
            }
        if path == "git/ref/heads/master":
            return {"sha": self.master}
        if path == "commits/master":
            return {"sha": self.master, "tree": _tree_id(self.tree(self.master))}
        if path.startswith("git/commits/"):
            return {"tree": _tree_id(self.tree(path.removeprefix("git/commits/")))}
        if path.startswith("actions/runs?head_sha=") and "select" in args[-1]:
            run = 100 + len(self._live_on)
            self._live_on[run] = path.split("=")[1].split("&")[0]
            return [run]
        if path.startswith("actions/runs?head_sha="):
            return [{"id": 1, "started": _iso(0)}] if self.lists_the_tips_run else []
        if (method, path.rsplit("/", 1)[-1]) == ("POST", "cancel"):
            self.cancelled.append(self._live_on[int(path.split("/")[2])])
            return None
        if path.startswith("actions/runs?status=in_progress"):
            now = self._tools.now()
            return [
                {"id": run, "started": _iso(now - age)}
                for run, (age, _) in self.live_runs.items()
            ]
        if path.startswith("actions/runs?status="):
            return []
        if path.startswith("actions/runs/"):
            return self.live_runs[int(path.split("/")[2])][1]
        if (method, path) == ("POST", "git/refs"):
            name = sent["ref"].removeprefix("refs/heads/")
            self.branches[name] = sent["sha"]
            self.stacked[name] = []
            return None
        if method == "DELETE" and path.startswith("git/refs/heads/"):
            if self.branches.pop(path.removeprefix("git/refs/heads/"), None) is None:
                raise _refused(422, "Reference does not exist")
            return None
        if (method, path) == ("POST", "merges"):
            if sent["head"] in self._conflicts or (
                sent["head"] in self._stack_conflicts and self.stacked[sent["base"]]
            ):
                raise _refused(409, "Merge conflict")
            self.stacked[sent["base"]].append(sent["head"])
            tip = self._commit(self.branches[sent["base"]], sent["head"])
            self.branches[sent["base"]] = tip
            return {"sha": tip}
        if (method, path) == ("POST", "pulls"):
            self.batch_prs.append(sent)
            return {"number": 5000}
        if path.startswith("issues/") and "/labels" in path:
            pr = path.split("/")[1]
            if method == "POST":
                self.labels[pr].add(sent["labels[]"])
                self.ever_labelled.add(pr)
            else:
                self.labels[pr].discard(path.rsplit("/", 1)[1])
            return None
        return self._tools.gh_json(*args, **kwargs)

    def gh(self, *args, **kwargs):
        if args[:3] == ("pr", "ready", "--undo"):
            self.prs[args[3]]["isDraft"] = True
            self.full_runs.append(args[3])
        elif args[:2] == ("pr", "ready"):
            if args[2] in self._unmergeable and self._stays_draft:
                raise _refused(422, "could not mark ready")
            self.prs[args[2]]["isDraft"] = False
            self.labels_at_ready[args[2]] = set(self.labels[args[2]])
        elif "PUT" in args and args[3].endswith("/merge"):
            pr = args[3].split("/")[-2]
            # GitHub merges neither a draft nor a head other than the one named.
            sent = dict(f.split("=", 1) for flag, f in pairwise(args) if flag == "-f")
            if pr in self._unmergeable or self.prs[pr]["isDraft"]:
                raise _refused(405, "Pull Request is not mergeable")
            if sent["sha"] != self.prs[pr]["headRefOid"]:
                raise _refused(409, "Head branch was modified")
            self.master = self._commit(self.master, sent["sha"])
            self.prs[pr].update(state="MERGED", mergeCommit={"oid": self.master})
            self.merged.append(pr)
        else:
            return self._tools.gh(*args, **kwargs)
        return subprocess.CompletedProcess(args, 0, "", "")

    def await_ci(self, sha, timeout, on_checks):
        """A ready PR's own head is green, or red if `own_red` names it; a batch follows `run`."""
        pr = self._pr_of(sha)
        if pr:
            if self.prs[pr]["isDraft"]:
                return CiVerdict(CI_PENDING, "draft")
            return CiVerdict(*((CI_RED, "CI RED") if pr in self._own_red else GREEN))
        verdict = self._run[0]
        if len(self._run) > 1:
            self._run.pop(0)
        return CiVerdict(*verdict)


def land(ln) -> None:
    """The merge wait as the pipeline runs it."""
    with turn.held(ln) as take_turn:
        batch.land(ln, take_turn)


def ticket_of(pr: str) -> str:
    """The ticket of a draft that asked for the turn after the holder, ordered by its number."""
    return str(2**62 + int(pr))


def answers(the_line, *prs) -> list[str]:
    """What each PR's own landing reads in its place on its next poll."""
    replies = [the_line("stand", pr, head_of(pr), ticket_of(pr)) for pr in prs]
    return [(reply.splitlines()[0].split()[1:] or [""])[0] for reply in replies]


def answered(the_line, pr: str) -> line.Answer:
    """The whole answer PR `pr`'s own landing reads in its place, seconds included."""
    reply = the_line("stand", pr, head_of(pr), ticket_of(pr))
    return line.Answer.read(reply.splitlines()[0].split()[1:])


# How long the clock `timed` drives says a batch's run took.
RUN_S = 300


def timed(ln, hub) -> dict[str, float]:
    """Drive `ln.tools.now` from a clock that only `sleep` and a batch's run move.

    Returns what it notes as the landing goes: `opened`, when the holder opened a batch's pull
    request, and each PR's number, when the holder answered that PR's place `merged`.
    """
    t, noted = [0.0], {}
    tools = ln.tools

    def sleep(seconds):
        t[0] += seconds
        tools.sleep(seconds)

    def gh_json(*args, **kwargs):
        opened = len(hub.batch_prs)
        done = tools.gh_json(*args, **kwargs)
        if len(hub.batch_prs) > opened:
            noted["opened"] = t[0]
        return done

    def await_ci(sha, timeout, on_checks):
        if sha in hub.branches.values():
            t[0] += RUN_S
        return tools.await_ci(sha, timeout, on_checks)

    def the_line(op, *args):
        if op == "answer" and line.MERGED in args:
            noted[args[0]] = t[0]
        return tools.line(op, *args)

    ln.tools = replace(
        tools,
        now=lambda: t[0],
        sleep=sleep,
        gh_json=gh_json,
        await_ci=await_ci,
        line=the_line,
    )
    return noted


# The other landing's batch, which holds the turn while this landing's own PR waits.
AHEAD = ("5", "6")


def waiting_behind(batch_of, turns=(False, True), fetch_rc=(0,), **build):
    """PR 999 waiting for a turn that `AHEAD`'s landing holds, with 7 in the line behind it.

    Returns the landing, the repository model, the line and the tip the holder published.
    """
    ln, hub, the_line = batch_of(
        drafts=("7",),
        fakes=Fakes(turn=list(turns), fetch_rc=list(fetch_rc)),
        over={"6": {}},
        **build,
    )
    # 6 still stands in the line: its holder merges it, so no other landing stacks it.
    the_line("join", "6", head_of("6"), ticket_of("6"))
    tip = hub.tip_of(*AHEAD)
    the_line("publish", AHEAD[0], tip, *AHEAD)
    return ln, hub, the_line, tip


def ask_next(ln):
    """PR 999's ask for the `next` grant, with 6 and 7 as the other places."""
    me = Place(OWN, head_of(OWN), 1)
    others = tuple(Place(pr, ticket=int(ticket_of(pr))) for pr in ("6", "7"))
    return batch_ahead.start_ahead(ln, me, others)


def releases(ln) -> list:
    """The lock names of each `next` grant `ln` gives back, in order."""
    released = []
    ln.tools = replace(
        ln.tools, try_slot=lambda names, cap: lambda: released.append(names)
    )
    return released


def merging_ahead(hub, ln, *merged: str):
    """`ln.tools`, with the holder's batch merging `merged` during the landing's first sleep."""
    slept = []

    def sleep(seconds):
        if not slept:
            hub.merge_outside(*merged)
        slept.append(seconds)

    return replace(ln.tools, sleep=sleep)


def standing(the_line) -> list[tuple[str, str]]:
    """The PR and head of each draft that stands in the line unanswered."""
    rows = the_line("waiting", str(line.FRESH_S)).splitlines()
    return [(pr, head) for pr, head, _ in (row.split() for row in rows)]
