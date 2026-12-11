"""Which lane of the line for the landing turn a landing stands in: bulk or single-task.

A landing is bulk when its PR is one of many that one piece of work lands: a fan-out batch's
PR, on the branch `fanout_lib.target.branch_name` names, or a PR from the branch of a
session that started a milestone (`findings_lib/milestone.py`). A PR that only closes an
issue in another branch's milestone joins that milestone too, and stays single-task. Every
other landing is single-task. A single-task landing goes ahead of the bulk landings that asked
shortly before it (`queue_machine.order`), so a session with one task can be closed out
without waiting on a fan-out's line.

A serial PR stands in the single-task lane whatever its branch, so it keeps the place it
asked for. A read that fails leaves the landing single-task, which is the order the line
kept before it had lanes.
"""

import re

from deploy_tools.land_lib import live_limit
from deploy_tools.land_lib.core.queue_state import Kind
from deploy_tools.land_lib.landing import Landing
from deploy_tools.land_lib.outcome import say
from dev.findings_lib.milestone import branch_of

# `worktree-fanout-<batch>`, or `worktree-<prefix>+fanout-<batch>` for the agent user.
_FANOUT_BRANCH = re.compile(r"worktree-(?:[^+/]+\+)?fanout-")


def bulk(ln: Landing) -> bool:
    """Whether `ln`'s landing stands in the bulk lane, decided on the first call.

    The first call that finds it bulk says so, because the landing then ranks behind the
    single-task landings that ask within the next hour.
    """
    if ln.bulk is None:
        ln.bulk = _decide(ln)
        if ln.bulk:
            say(
                f"PR #{ln.opts.pr} stands in the bulk lane, behind single-task landings "
                "that ask within the hour"
            )
    return ln.bulk


def _decide(ln: Landing) -> bool:
    view = live_limit.fail_open(lambda: ln.view("headRefName,headRefOid,milestone"))
    if not view:
        return False
    branch = view.get("headRefName") or ""
    owns_milestone = branch_of(view.get("milestone")) == branch
    if not (_FANOUT_BRANCH.match(branch) or owns_milestone):
        return False
    head = view.get("headRefOid") or ""
    paths = live_limit.fail_open(lambda: ln.changed_paths(head))
    return paths is None or live_limit.kind(paths) is not Kind.SERIAL
