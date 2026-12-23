"""The label, claim and blocker plans undo each other and reach a fixed point.

`_apply` plays a plan's gh argv onto an `Issue` the way GitHub would, and raises on any argv
shape it does not know, so a plan that grows a new edit fails here until the model learns it.
The seed and the example count come from `tests/hypothesis_profiles.py`.

Run: uv run pytest scripts/dev/tests/findings/test_plans_properties.py
"""

from dataclasses import replace
from datetime import date, timedelta

from hypothesis import assume, given
from hypothesis import strategies as st

from dev.findings_lib.issue_model import (
    HOLD_LABELS,
    LABELS,
    OPERATOR_ASSIST,
    OPERATOR_ONLY,
    PR_REPO,
    Blocker,
    Comment,
    Issue,
    IssueState,
    claim_comment,
    release_comment,
    trailer,
)
from dev.findings_lib.milestone import branch_of, description_for
from dev.findings_lib.plans import (
    ClaimRefused,
    plan_block,
    plan_claim,
    plan_close,
    plan_defer,
    plan_hold,
    plan_lift,
    plan_open,
    plan_release,
    plan_remedy,
)

WT = "worktree-a"
OTHER = "worktree-b"
NUMBER = 500
TODAY = date(2026, 12, 3)
FOCUS = "Focus"
MILESTONES = {FOCUS: {"title": FOCUS, "number": 7, "description": description_for(WT)}}

_DAYS = st.integers(-5, 5).map(lambda d: TODAY + timedelta(days=d))
_LABEL = st.sampled_from(sorted(LABELS)) | st.text()
_LABELS = st.frozensets(_LABEL, max_size=6)
_HISTORY = st.sampled_from(
    [(), (claim_comment(OTHER, None, "t"), release_comment(OTHER, "t", None))]
)


def _url(number: int, repo: str = PR_REPO) -> str:
    return f"https://github.com/{repo}/issues/{number}"


_BLOCKER = st.builds(
    lambda n, state, repo: Blocker(n, state, _url(n, repo)),
    st.integers(1, 40),
    st.sampled_from(IssueState),
    st.sampled_from([PR_REPO, "someone/else"]),
)
_BLOCKERS = st.lists(_BLOCKER, max_size=4, unique_by=lambda b: b.url).map(tuple)


def _issue(labels, *, comments=(), blockers=(), milestone=None) -> Issue:
    return Issue(
        number=NUMBER,
        title="t",
        state=IssueState.OPEN,
        labels=labels,
        comments=tuple(Comment(b, viewer_did_author=True) for b in comments),
        blockers=blockers,
        milestone=milestone,
    )


def _matches(blocker: Blocker, ref: str) -> bool:
    if ref.isdigit():
        return blocker.url == _url(int(ref))
    return blocker.url == ref


def _apply(issue: Issue, plans: list[list[str]]) -> Issue:
    """``issue`` as GitHub leaves it once each argv in ``plans`` has run."""
    for argv in plans:
        verb, n, rest = argv[1], argv[2], argv[3:]
        assert argv[0] == "issue" and n == str(issue.number), argv
        if verb == "comment":
            assert rest[0] == "--body" and len(rest) == 2, argv
            post = Comment(rest[1], viewer_did_author=True)
            issue = replace(issue, comments=(*issue.comments, post))
            continue
        if verb == "reopen":
            assert not rest, argv
            issue = replace(issue, state=IssueState.OPEN)
            continue
        assert verb == "edit", argv
        while rest:
            flag, *rest = rest
            if flag == "--remove-milestone":
                issue = replace(issue, milestone=None)
                continue
            value, *rest = rest
            if flag == "--add-label":
                issue = replace(issue, labels=issue.labels | {value})
            elif flag == "--remove-label":
                issue = replace(issue, labels=issue.labels - {value})
            elif flag == "--body":
                issue = replace(issue, body=value)
            elif flag == "--milestone":
                issue = replace(issue, milestone=MILESTONES[value])
            elif flag == "--add-blocked-by":
                added = [
                    Blocker(int(r), IssueState.OPEN, _url(int(r)))
                    for r in value.split(",")
                    if not any(_matches(b, r) for b in issue.blockers)
                ]
                issue = replace(issue, blockers=(*issue.blockers, *added))
            elif flag == "--remove-blocked-by":
                refs = value.split(",")
                kept = [
                    b for b in issue.blockers if not any(_matches(b, r) for r in refs)
                ]
                issue = replace(issue, blockers=tuple(kept))
            else:
                raise AssertionError(f"no model for {flag} in {argv}")
    return issue


def _state(issue: Issue) -> tuple:
    """Everything a plan may change except the comment thread, which only grows."""
    return (
        issue.labels,
        issue.holder,
        issue.milestone_title,
        frozenset(issue.blockers),
    )


_STARTS = st.sampled_from(
    [
        None,
        MILESTONES[FOCUS],
        {"title": "Operator", "number": 3, "description": ""},
        {"title": "Old work", "number": 4, "description": description_for(OTHER)},
        {
            "title": "Closed project",
            "number": 5,
            "description": description_for(OTHER, project=True),
        },
    ]
)


@given(
    labels=_LABELS,
    history=_HISTORY,
    start=_STARTS,
    session_milestone=st.sampled_from([None, FOCUS]),
    open_milestones=st.frozensets(st.sampled_from([3, 4])),
)
def test_a_claim_then_its_release_restores_the_issue(
    labels, history, start, session_milestone, open_milestones
):
    """Everything but the milestone comes back; the milestone too unless the claim took it.

    An issue that starts in a milestone ends in none when the claim moved it to the session
    milestone, or when it started in the claiming worktree's own milestone. One in an open
    milestone no branch owns stays there through both.
    """
    before = _issue(labels | {"claude"}, comments=history, milestone=start)
    try:
        claim = plan_claim(
            before,
            worktree=WT,
            session=None,
            when="t",
            today=TODAY,
            milestone=session_milestone,
            open_milestones=open_milestones,
        )
    except ClaimRefused:
        assume(False)
    claimed = _apply(before, claim)
    assert claimed.holder == WT
    kept = (
        start is not None
        and branch_of(start) is None
        and start["number"] in open_milestones
    )
    moved_to = None if kept else session_milestone
    assert claimed.milestone_title == (moved_to or before.milestone_title)
    after = _apply(claimed, plan_release(claimed, worktree=WT, when="t", reason=None))
    lost = start is not None and (moved_to is not None or branch_of(start) == WT)
    assert _state(after) == _state(replace(before, milestone=None if lost else start))


_OWNERS = st.sampled_from([OTHER, "worktree-c"])


@given(
    owner=_OWNERS,
    launched_by=st.none() | _OWNERS | st.just(WT),
    history=_HISTORY,
    session_milestone=st.sampled_from([None, FOCUS]),
)
def test_a_project_admits_only_a_batch_its_own_branch_launched(
    owner, launched_by, history, session_milestone
):
    """A claim on another branch's open project lands only when that branch launched it.

    A claim that lands leaves the issue in the project, whatever session milestone the
    claiming worktree has.
    """
    project = {
        "title": "Project",
        "number": 6,
        "description": description_for(owner, project=True),
    }
    before = _issue(frozenset({"claude"}), comments=history, milestone=project)
    try:
        claim = plan_claim(
            before,
            worktree=WT,
            session=None,
            when="t",
            today=TODAY,
            milestone=session_milestone,
            open_milestones=frozenset({6}),
            reserved_by=project,
            launched_by=launched_by,
        )
    except ClaimRefused:
        assert launched_by != owner
        return
    assert launched_by == owner
    claimed = _apply(before, claim)
    assert claimed.holder == WT
    assert claimed.milestone == project


_BRANCH = st.sampled_from(["worktree-fanout-500", OTHER, WT])


@given(
    closing_heads=st.frozensets(_BRANCH, max_size=3),
    continues=st.none() | _BRANCH,
    history=_HISTORY,
)
def test_only_an_open_pr_on_the_continued_branch_lets_a_claim_through(
    closing_heads, continues, history
):
    """An open PR that closes the issue refuses the claim unless its branch is `continues`."""
    before = _issue(frozenset({"claude"}), comments=history)
    try:
        claim = plan_claim(
            before,
            worktree=WT,
            session=None,
            when="t",
            today=TODAY,
            open_milestones=frozenset(),
            closing_heads=closing_heads,
            continues=continues,
        )
    except ClaimRefused:
        assert closing_heads - {continues}
        return
    assert closing_heads <= {continues}
    assert _apply(before, claim).holder == WT


_PLANNERS = {
    "claim": (
        st.just({}),
        lambda issue: plan_claim(
            issue,
            worktree=WT,
            session=None,
            when="t",
            today=TODAY,
            milestone=FOCUS,
            open_milestones=frozenset(),
        ),
    ),
    "defer": (st.fixed_dictionaries({"until": st.none() | _DAYS}), plan_defer),
}


def _plan(issue: Issue, plan, kwargs: dict) -> list[list[str]] | None:
    """The argv ``plan`` makes for ``issue``, or None when the issue refuses it."""
    try:
        return plan(issue, **kwargs)
    except ClaimRefused:
        return None


@given(
    name=st.sampled_from(sorted(_PLANNERS)),
    labels=_LABELS,
    history=_HISTORY,
    blockers=_BLOCKERS,
    data=st.data(),
)
def test_running_a_plan_twice_leaves_what_running_it_once_did(
    name, labels, history, blockers, data
):
    """A plan re-made from the state its first run left adds no edit of its own.

    A claim's second run plans nothing at all; a deferral's may refuse instead.
    """
    args, plan = _PLANNERS[name]
    kwargs = data.draw(args, label="kwargs")
    issue = _issue(labels, comments=history, blockers=blockers)
    first = _plan(issue, plan, kwargs)
    once = _apply(issue, first or [])
    second = _plan(once, plan, kwargs)
    assert _state(_apply(once, second or [])) == _state(once)
    if name == "claim" and first is not None:
        assert second == []


_LABEL_PLANS = {
    "no-vetted-remediation": (
        "no-vetted-remediation",
        st.fixed_dictionaries({"remedy": st.just("Pin the digest.")}),
        plan_remedy,
    ),
}


@given(name=st.sampled_from(sorted(_LABEL_PLANS)), labels=_LABELS, data=st.data())
def test_a_label_plan_flips_only_its_own_label_and_then_refuses(name, labels, data):
    label, args, plan = _LABEL_PLANS[name]
    kwargs = data.draw(args, label="kwargs")
    issue = _issue(labels | {"claude", label})
    first = _plan(issue, plan, kwargs)
    assume(first is not None)
    once = _apply(issue, first or [])
    assert once.labels ^ issue.labels == {label}
    assert _plan(once, plan, kwargs) is None


@given(label=st.sampled_from(HOLD_LABELS), labels=_LABELS, history=_HISTORY)
def test_a_hold_leaves_one_hold_and_only_its_own_lift_takes_it_off(
    label, labels, history
):
    issue = _issue(labels | {"claude"}, comments=history)
    first = _plan(issue, plan_hold, {"label": label, "ask": "Run it?"})
    assume(first is not None)
    held = _apply(issue, first or [])
    assert held.labels & set(HOLD_LABELS) == {label}
    assert held.labels - set(HOLD_LABELS) == issue.labels - set(HOLD_LABELS)
    if label == OPERATOR_ONLY:
        assert _plan(held, plan_lift, {"label": OPERATOR_ASSIST, "answer": "y"}) is None
    lift = _plan(held, plan_lift, {"label": label, "answer": "y"})
    assert lift is not None
    assert _apply(held, lift).hold is None


@given(
    label=st.sampled_from(HOLD_LABELS),
    lift=st.booleans(),
    labels=_LABELS,
    history=_HISTORY,
    data=st.data(),
)
def test_a_hold_or_lift_cut_short_is_finished_by_a_rerun(
    label, lift, labels, history, data
):
    """A gh call that fails after any step loses nothing: the same command again finishes it.

    A comment may be posted twice, so the threads are compared as sets.
    """
    if lift:
        plan, kwargs = plan_lift, {"label": label, "answer": "y"}
        labels = labels | {label}
    else:
        plan, kwargs = plan_hold, {"label": label, "ask": "Run it?"}
    issue = _issue(labels | {"claude"}, comments=history)
    first = _plan(issue, plan, kwargs)
    if first is None:
        assume(False)
        return
    whole = _apply(issue, first)
    cut = _apply(issue, first[: data.draw(st.integers(0, len(first)), label="steps")])
    rerun = _apply(cut, _plan(cut, plan, kwargs) or [])
    assert _state(rerun) == _state(whole)
    assert {c.body for c in rerun.comments} == {c.body for c in whole.comments}


@given(
    labels=_LABELS,
    source=st.sampled_from(["backprop", "session"]),
    leftover=st.booleans(),
    data=st.data(),
)
def test_a_reopen_cut_short_is_finished_by_a_rerun(labels, source, leftover, data):
    """A gh call that fails before a reopen ends leaves the issue closed, so a rerun repeats it."""

    def plan(issue):
        outcome, _, plans = plan_open(
            issue,
            title="t",
            body="Regression: 5 since it closed.",
            labels=["claude", *(["review-leftover"] if leftover else [])],
            fp="f" * 12,
            source=source,
        )
        return outcome, plans

    fixed = replace(
        _issue(labels | {"claude"}),
        state=IssueState.CLOSED,
        body="Old detail." + trailer("f" * 12, "backprop"),
    )
    outcome, first = plan(fixed)
    assume(outcome == "reopened")
    whole = _apply(fixed, first)
    steps = data.draw(st.integers(0, len(first) - 1), label="steps")
    cut = _apply(fixed, first[:steps])
    rerun = _apply(cut, plan(cut)[1])
    assert whole.is_open
    assert replace(rerun, comments=()) == replace(whole, comments=())
    assert {c.body for c in rerun.comments} == {c.body for c in whole.comments}


@given(
    blockers=_BLOCKERS,
    on=st.lists(st.integers(1, 40), min_size=1, max_size=3, unique=True),
)
def test_clearing_the_blockers_a_block_added_restores_the_blocked_by_state(
    blockers, on
):
    before = _issue(frozenset({"claude"}), blockers=blockers)
    assume(not any(_matches(b, str(n)) for b in blockers for n in on))
    refs = [str(n) for n in on]
    blocked = _apply(before, plan_block(before, on=refs, clear=False))
    assert {f"#{n}" for n in on} <= set(blocked.open_blockers)
    after = _apply(blocked, plan_block(blocked, on=refs, clear=True))
    assert frozenset(after.blockers) == frozenset(before.blockers)


# The label families the issue fields, the issue type and the re-observation count replaced.
_RETIRED_PREFIXES = ("domain/", "severity/", "kind/", "not-before:")


def _retired(name: str) -> bool:
    return name == "escalated" or name.startswith(_RETIRED_PREFIXES)


def _added_labels(plans: list[list[str]]) -> set[str]:
    return {
        argv[i + 1]
        for argv in plans
        for i, flag in enumerate(argv[:-1])
        if flag in ("--label", "--add-label")
    }


def test_labels_names_no_retired_label():
    """`sync-labels` and `open` create every `LABELS` key, so one listed here comes back."""
    assert (
        _retired("escalated")
        and _retired("domain/cicd")
        and not _retired(OPERATOR_ONLY)
    )
    assert sorted(n for n in LABELS if _retired(n)) == []


_ADDING_PLANS = {
    **{name: (args, plan) for name, (_, args, plan) in _LABEL_PLANS.items()},
    "close": (
        st.fixed_dictionaries({"outcome": st.sampled_from(["refuted", "accepted"])}),
        lambda issue, outcome: plan_close(issue.number, outcome=outcome, reason="why"),
    ),
}


@given(name=st.sampled_from(sorted(_ADDING_PLANS)), labels=_LABELS, data=st.data())
def test_no_plan_adds_a_retired_label(name, labels, data):
    args, plan = _ADDING_PLANS[name]
    plans = _plan(_issue(labels | {"claude"}), plan, data.draw(args, label="kwargs"))
    assert not [n for n in _added_labels(plans or []) if _retired(n)]
