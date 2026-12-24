"""`judge` lets a retry start only on an open PR's new head that passed and is the same update."""

import json

import agent_toolbox
import branch_rebuild
import checkout_wait
from ci_verdict import CIVerdict
from hypothesis import given
from hypothesis import strategies as st

OLD = "a" * 40
_pulls = st.builds(
    branch_rebuild.PullState,
    state=st.sampled_from(("OPEN", "MERGED", "CLOSED")),
    head=st.sampled_from((OLD, "b" * 40)),
    base=st.just("master"),
    ci=st.sampled_from(CIVerdict),
    soaked=st.booleans(),
    same_update=st.booleans(),
)


@given(pull=_pulls)
def test_a_retry_starts_only_on_a_new_head_that_passed(pull):
    ready = branch_rebuild.judge(pull, OLD) == (True, "")
    passed = pull.ci is CIVerdict.PASS and pull.soaked and pull.same_update
    assert ready == (pull.state == "OPEN" and pull.head != OLD and passed)


_line = st.sampled_from(("image: x:1.2", "image: x:1.3", "- a", "+ b", ""))
_changes = st.lists(st.tuples(st.sampled_from("+-"), _line), min_size=1, max_size=4)


@given(old=_changes, new=_changes, at=st.integers(1, 99), context=_line)
def test_two_heads_are_one_update_when_their_changed_lines_match(old, new, at, context):
    """Where a hunk sits and what surrounds it may move with master; the changed lines may not."""

    def lines(changes, start):
        hunk = [f"@@ -{start} +{start} @@", f" {context}{start}"]
        patch = "\n".join([*hunk, *(sign + text for sign, text in changes)])
        entry = {"filename": "f", "patch": patch}
        return branch_rebuild.update_lines({"files": [entry]})

    def by_sign(changes):
        return [[t for s, t in changes if s == sign] for sign in "-+"]

    assert (lines(old, 1) == lines(new, at)) == (by_sign(old) == by_sign(new))


_json = st.recursive(
    st.none() | st.booleans() | st.integers() | st.text(max_size=5),
    lambda inner: (
        st.lists(inner, max_size=3)
        | st.dictionaries(
            st.sampled_from(("state", "check_runs", "files", "patch", "context")), inner
        )
    ),
    max_leaves=8,
)
_answers = st.one_of(_json.map(json.dumps), st.text(max_size=20))


@given(answer=_answers, view_reads=st.booleans())
def test_an_answer_of_another_shape_never_starts_a_retry(answer, view_reads):
    """Every read gets `answer`; an exception would lose the run's digest."""
    view = {"state": "OPEN", "headRefOid": "b" * 40, "baseRefName": "master"}

    def run(argv, cwd=None, timeout=120, stdin_text=None):
        reads = view_reads and argv[:3] == ["gh", "pr", "view"]
        return (0, json.dumps(view) if reads else answer)

    def tick(argv, **kwargs):
        return (0, "ticked") if argv[0] != "gh" else run(argv)

    now = [0.0]

    def sleep(seconds):
        now[0] += seconds

    rebuilt = branch_rebuild.rebuild(
        71,
        OLD,
        "o/r",
        "/clone",
        agent_toolbox.AgentTools(run=tick),
        branch_rebuild.POLL_S,
        lambda: now[0],
        sleep,
    )
    assert rebuilt.retried and rebuilt.problem


@given(answer=_answers, prom=st.sampled_from(("", "1" * 40)))
def test_a_checkout_wait_on_an_answer_of_another_shape_starts_no_retry(answer, prom):
    head = f'homelab_checkout_head_info{{sha="{prom}"}} 1\n'
    now = [0.0]

    def sleep(seconds):
        now[0] += seconds

    tools = agent_toolbox.AgentTools(
        run=lambda argv, **kwargs: (0, answer), read_file=lambda path: head
    )
    wait = checkout_wait.CheckoutWait("o/r", tools, 9e9, lambda: now[0], sleep)
    remedy = wait.catch_up(71, OLD, "2" * 40)
    assert not remedy.retried and remedy.problem
    assert now[0] == checkout_wait.WAIT_S
