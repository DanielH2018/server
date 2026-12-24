"""tested_tree answers `proven` only for a green status this repository's CI recorded.

A push must carry the recorded tree. A pull-request head needs a record for any tree.

Run: uv run pytest scripts/dev/tests/ci/test_tested_tree.py
"""

import time

import pytest

from dev import tested_tree
from lib.git_testing import commit, git, git_out, init_repo
from lib.json_types import JsonObject, JsonValue, as_object

REPO_NAME = "o/r"
SQUASH = "a" * 40
HEAD = "b" * 40
TREE = "c" * 40
OTHER_TREE = "d" * 40


def _api(pulls, statuses):
    """A `get` that serves the two endpoints; an Exception value is raised."""

    def get(path: str) -> JsonValue:
        body = pulls if path.endswith("/pulls") else statuses
        if isinstance(body, Exception):
            raise body
        return body

    return get


def _pr(merge_commit_sha=SQUASH) -> list[JsonValue]:
    return [{"merge_commit_sha": merge_commit_sha, "head": {"sha": HEAD}}]


RUN_URL = f"https://github.com/{REPO_NAME}/actions/runs/123456"


def _status(
    tree=TREE,
    state="success",
    context=tested_tree.CONTEXT,
    login=tested_tree.CREATOR,
    target_url: str | None = RUN_URL,
) -> list[JsonValue]:
    return [
        {
            "context": context,
            "state": state,
            "description": tree,
            "creator": {"login": login},
            "target_url": target_url,
        }
    ]


def _prove(pulls, statuses, tree=TREE, sha=SQUASH):
    return bool(tested_tree.tested_run(_api(pulls, statuses), REPO_NAME, sha, tree)[0])


def test_equal_trees_are_proven():
    assert _prove(_pr(), _status()) is True


def test_a_proven_tree_names_the_run_that_recorded_it():
    run, _ = tested_tree.tested_run(_api(_pr(), _status()), REPO_NAME, SQUASH, TREE)
    assert run == RUN_URL


def test_unequal_trees_are_not_proven():
    assert _prove(_pr(), _status(tree=OTHER_TREE)) is False


def test_a_failed_or_foreign_status_is_not_proven():
    assert _prove(_pr(), _status(state="failure")) is False
    assert _prove(_pr(), _status(context="ci/other")) is False


def test_a_status_from_another_creator_is_not_proven():
    assert _prove(_pr(), _status(login="fake-operator")) is False
    status = _status()
    del as_object(status[0], "status")["creator"]
    assert _prove(_pr(), status) is False


def test_a_status_not_pointing_at_this_repositorys_runs_is_not_proven():
    for url in (
        None,
        "",
        "https://example.invalid/o/r/actions/runs/1",
        "https://github.com/fake-owner/r/actions/runs/1",
        f"https://github.com/{REPO_NAME}/actions/runs/",
        f"https://github.com/{REPO_NAME}/actions/runs/1/attempts/2",
        f"https://github.com/{REPO_NAME}x/actions/runs/1",
    ):
        assert _prove(_pr(), _status(target_url=url)) is False, url


def test_a_pr_that_merely_contains_the_commit_is_not_proven():
    assert _prove(_pr(merge_commit_sha="e" * 40), _status()) is False


def test_a_commit_with_no_pr_is_not_proven():
    assert _prove([], _status()) is False


def test_an_unreadable_api_is_not_proven():
    assert _prove(OSError("boom"), _status()) is False
    assert _prove(_pr(), ValueError("not json")) is False
    assert _prove({"message": "Not Found"}, _status()) is False


@pytest.mark.parametrize(
    ("head", "field"), [({"sha": 7}, "pull.head.sha"), (HEAD, "pull.head")]
)
def test_a_malformed_pull_is_not_proven_and_the_reason_names_its_field(head, field):
    pulls = [{"merge_commit_sha": SQUASH, "head": head}]
    run, reason = tested_tree.tested_run(
        _api(pulls, _status()), REPO_NAME, SQUASH, TREE
    )
    assert run == ""
    assert field in reason


def test_an_unreadable_tree_is_not_proven():
    """An empty or malformed id must not equal an empty status description."""
    assert _prove(_pr(), _status(tree=""), tree="") is False
    assert _prove(_pr(), _status(tree="nope"), tree="nope") is False
    assert _prove(_pr(), _status(), sha="") is False


def _prove_head(statuses, head=HEAD):
    return tested_tree.head_is_proven(_api([], statuses), REPO_NAME, head)[0]


def test_a_head_with_a_green_record_for_any_tree_is_proven():
    # A head carries one status per context and run, newest first.
    newer = _status(context="ci/other") + _status(state="failure")
    assert _prove_head(newer + _status(tree=OTHER_TREE)) is True


@pytest.mark.parametrize(
    "statuses",
    [
        [],
        _status(login="fake-operator"),
        _status(target_url="https://github.com/fake-owner/r/actions/runs/1"),
        _status(tree="a batch"),
        OSError("down"),
    ],
    ids=["none", "creator", "run-url", "no-tree", "unreadable"],
)
def test_a_head_without_a_green_record_from_this_repositorys_ci_is_not_proven(statuses):
    assert _prove_head(statuses) is False


TIP = "e" * 40
CHECK = "pull + boot changed images"


def _batch_api(*answers: list[JsonValue], tip=TIP, statuses=None):
    """A `get` for a head a batch recorded: each check-run read takes the next of `answers`."""
    pages = iter(answers)
    fixed: dict[str, JsonValue] = {
        f"repos/{REPO_NAME}/commits/{HEAD}/statuses?per_page=100": (
            _status() if statuses is None else statuses
        ),
        f"repos/{REPO_NAME}/actions/runs/123456": {"head_sha": tip},
    }
    checks = f"repos/{REPO_NAME}/commits/{tip}/check-runs?check_name=pull%20%2B%20boot%20changed%20images&per_page=100"

    def get(path: str) -> JsonValue:
        return {"check_runs": next(pages)} if path == checks else fixed[path]

    return get


def _check(conclusion: str | None, name=CHECK) -> JsonValue:
    status = "completed" if conclusion else "in_progress"
    return {"name": name, "status": status, "conclusion": conclusion}


def _prove_check(get) -> tuple[bool, list[float]]:
    slept: list[float] = []
    proven, _ = tested_tree.check_is_proven(get, REPO_NAME, HEAD, CHECK, slept.append)
    return proven, slept


def test_a_check_green_on_the_batchs_tip_is_proven_without_a_wait():
    assert _prove_check(_batch_api([_check("success")])) == (True, [])


def test_a_check_the_batch_is_still_running_is_waited_for():
    ends = [_check(None)], [_check(None)], [_check("success")]
    poll = tested_tree.CHECK_POLL_S
    assert _prove_check(_batch_api(*ends)) == (True, [poll, poll])


def test_a_check_that_outlasts_the_wait_is_not_proven():
    polls = tested_tree.CHECK_WAIT_S // tested_tree.CHECK_POLL_S + 1
    proven, slept = _prove_check(_batch_api(*[[_check(None)]] * polls))
    assert (proven, sum(slept)) == (False, tested_tree.CHECK_WAIT_S)


@pytest.mark.parametrize(
    "get",
    [
        _batch_api([_check("failure")]),
        _batch_api([_check("success"), _check("failure")]),
        _batch_api([_check("skipped")]),
        _batch_api([_check("cancelled")]),
        _batch_api([]),
        _batch_api([_check("success", name="another check")]),
        _batch_api([_check("success")], statuses=[]),
        # The PR's own earlier run: the check on this head is the one that is asking.
        _batch_api([_check("success")], tip=HEAD),
        _batch_api([_check("success")], tip="main"),
        _api([], OSError("down")),
    ],
    ids=[
        *["red", "one-red", "skipped", "cancelled", "absent", "another-name"],
        *["no-record", "own-run", "no-commit", "unreadable"],
    ],
)
def test_a_check_with_no_green_run_on_a_batchs_tip_is_not_proven(get):
    assert _prove_check(get) == (False, [])


def test_main_answers_the_pull_request_question_from_the_head_alone(
    tmp_path, monkeypatch
):
    output = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    argv = ["prove-head", "--repo", REPO_NAME, "--head", HEAD]

    assert tested_tree.main(argv, _api(OSError("no pulls read"), _status())) == 0
    assert output.read_text() == "proven=true\nbase=\n"


def test_main_writes_the_answer_and_exits_zero_when_the_lookup_fails(
    tmp_path, monkeypatch, capsys
):
    output = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    argv = ["prove", "--repo", REPO_NAME, "--sha", SQUASH, "--tree", TREE]

    assert tested_tree.main(argv, _api(OSError("down"), [])) == 0
    assert output.read_text() == "proven=false\nbase=\n"
    assert "proven=false" in capsys.readouterr().out


def tree_of(sha: str) -> str:
    return "c" + sha[1:]


def _chain(*shas) -> list[JsonValue]:
    """The commits API's listing for a linear history, newest first; the last is a root."""
    return [
        {
            "sha": sha,
            "commit": {"tree": {"sha": tree_of(sha)}},
            "parents": [{"sha": parent}] if parent else [],
        }
        for sha, parent in zip(shas, [*shas[1:], None], strict=True)
    ]


def _gate(conclusion) -> JsonObject:
    run = {"name": tested_tree.CI_GATE_NAME, "status": "completed"}
    return {"check_runs": [run | {"conclusion": conclusion}]}


def _history(gates):
    """A `get` serving the commit listing and each ancestor's check-runs; counts the reads."""
    listing = _chain(SQUASH, *gates)
    asked = []

    def get(path: str) -> JsonValue:
        if "/check-runs" in path:
            sha = path.split("/commits/")[1].split("/")[0]
            asked.append(sha)
            if isinstance(gates[sha], Exception):
                raise gates[sha]
            return gates[sha]
        return listing

    return get, asked


PARENT, GRANDPARENT = "1" * 40, "2" * 40


def test_a_green_parent_is_the_base_and_costs_one_check_run_read():
    get, asked = _history({PARENT: _gate("success"), GRANDPARENT: _gate("success")})
    assert tested_tree.green_base(get, REPO_NAME, SQUASH)[0] == PARENT
    assert asked == [PARENT]


@pytest.mark.parametrize("parent", [_gate("failure"), {"check_runs": []}])
def test_a_red_or_unfinished_parent_is_skipped_for_the_ancestor_behind_it(parent):
    get, _ = _history({PARENT: parent, GRANDPARENT: _gate("success")})
    assert tested_tree.green_base(get, REPO_NAME, SQUASH)[0] == GRANDPARENT


def test_no_green_ancestor_within_the_walk_is_no_base():
    shas = [f"{n:040x}" for n in range(1, tested_tree.MAX_BASE_WALK + 3)]
    gates = dict.fromkeys(shas, _gate("failure")) | {shas[-1]: _gate("success")}
    get, asked = _history(gates)
    assert tested_tree.green_base(get, REPO_NAME, SQUASH)[0] == ""
    assert len(asked) == tested_tree.MAX_BASE_WALK


def test_an_unreadable_history_is_no_base():
    def down(path):
        raise OSError("down")

    assert tested_tree.green_base(down, REPO_NAME, SQUASH)[0] == ""


@pytest.mark.parametrize(
    ("page", "field"), [([], "check-runs"), ({"check_runs": {}}, "check_runs")]
)
def test_a_malformed_check_run_page_is_no_base_and_the_reason_names_its_field(
    page, field
):
    get, _ = _history({PARENT: page, GRANDPARENT: _gate("success")})
    base, reason = tested_tree.green_base(get, REPO_NAME, SQUASH)
    assert base == ""
    assert f"ValueError: {field}:" in reason


GREEN, RED, UNFINISHED = _gate("success"), _gate("failure"), {"check_runs": []}
GREAT = "3" * 40


def push_api(gates, recorded):
    """A `get` for SQUASH on top of `gates`, whose `recorded` commits' PRs recorded their trees."""
    history, _ = _history(gates)
    records = {"b" + sha[1:]: _status(tree=tree_of(sha)) for sha in recorded}

    def get(path: str) -> JsonValue:
        sha = path.split("/commits/")[-1].split("/")[0]
        if path.endswith("/pulls"):
            return [{"merge_commit_sha": sha, "head": {"sha": "b" + sha[1:]}}]
        if "/statuses" in path:
            return records.get(sha, [])
        return history(path)

    return get


def _prove_push(tmp_path, monkeypatch, gates, recorded) -> str:
    """What `prove` writes for SQUASH over `push_api(gates, recorded)`."""
    output = tmp_path / "out"
    output.unlink(missing_ok=True)
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    argv = ["prove", "--repo", REPO_NAME, "--sha", SQUASH, "--tree", tree_of(SQUASH)]
    assert tested_tree.main(argv, push_api(gates, recorded)) == 0
    return output.read_text()


@pytest.mark.parametrize(
    ("gates", "recorded"),
    [
        ({PARENT: GREEN}, [SQUASH]),
        ({PARENT: UNFINISHED, GRANDPARENT: GREEN}, [SQUASH, PARENT]),
    ],
    ids=["green-parent", "unfinished-parent-proven-on-green"],
)
def test_main_proves_a_recorded_push_on_a_green_or_proven_parent(
    tmp_path, monkeypatch, gates, recorded
):
    answer = _prove_push(tmp_path, monkeypatch, gates, recorded)
    assert answer == "proven=true\nbase=\n"


@pytest.mark.parametrize(
    ("gates", "recorded", "base", "why"),
    [
        ({PARENT: GREEN}, [], PARENT, "carries tree"),
        ({PARENT: RED, GRANDPARENT: GREEN}, [SQUASH], GRANDPARENT, "11111111 failed"),
        # The parent has a record of its own, which its red gate overrules.
        (
            {PARENT: RED, GRANDPARENT: GREEN},
            [SQUASH, PARENT],
            GRANDPARENT,
            "11111111 failed",
        ),
        (
            {PARENT: UNFINISHED, GRANDPARENT: GREEN},
            [SQUASH],
            GRANDPARENT,
            "11111111 is unfinished",
        ),
        (
            {PARENT: UNFINISHED, GRANDPARENT: RED, GREAT: GREEN},
            [SQUASH, PARENT],
            GREAT,
            "parent 11111111 is not proven: the gate of 22222222 failed",
        ),
        ({PARENT: OSError("down")}, [SQUASH], "", "its parents failed: OSError"),
        ({}, [SQUASH], "", "the commit listing ends 0 commit(s) back"),
    ],
    ids=[
        *["no-record", "red-parent", "recorded-red-parent", "unfinished-parent"],
        *["red-grandparent", "unreadable-parent", "no-parent-listed"],
    ],
)
def test_main_names_the_base_and_the_reason_for_an_unproven_push(
    tmp_path, monkeypatch, capsys, gates, recorded, base, why
):
    answer = _prove_push(tmp_path, monkeypatch, gates, recorded)
    assert answer == f"proven=false\nbase={base}\n"
    assert why in capsys.readouterr().out


def test_a_push_with_no_green_ancestor_within_the_walk_is_unproven(
    tmp_path, monkeypatch
):
    shas = [f"{n:040x}" for n in range(1, tested_tree.MAX_BASE_WALK + 2)]
    gates = dict.fromkeys(shas, UNFINISHED) | {shas[-1]: GREEN}
    recorded = [SQUASH, *shas]
    answer = _prove_push(tmp_path, monkeypatch, gates, recorded)
    assert answer == "proven=false\nbase=\n"
    del gates[shas[0]]
    answer = _prove_push(tmp_path, monkeypatch, gates, recorded)
    assert answer == "proven=true\nbase=\n"


@pytest.mark.parametrize(
    ("body", "members"),
    [
        ("Landing batch.\n\nMembers: #7 #8 #9\n", [7, 8, 9]),
        ("Members: #7 #8\r\nmore\r\n", [7, 8]),
        ("Members: #1 #2 #3 #4 #5 #6", [1, 2, 3, 4, 5, 6]),
        ("Members: #1 #2 #3 #4 #5 #6 #7", []),
        ("Members: 7 8", []),
        ("see Members: #7", []),
        ("Members: #7 #8 and more", []),
        ("Members: #7\nMembers: #8", []),
        ("Members: #7 #7", []),
    ],
    ids=[
        *["named", "crlf", "six", "seven", "bare", "inline", "trailing"],
        *["two-lines", "repeated"],
    ],
)
def test_a_batch_names_its_members_on_one_line_or_names_none(body, members):
    assert tested_tree.batch_members(body) == members


def _batch(tmp_path, second: dict[str, str] | None = None):
    """A checkout whose origin serves two member heads; (checkout, base, heads, trees).

    The checkout holds master alone, as a pull-request run's does, so the heads reach it only
    through the fetch. The trees are what git's own squash merge of each head makes, in turn.
    `second` is what the second member changes; the first changes `a.txt`.
    """
    origin = init_repo(tmp_path / "origin")
    git(origin, "config", "uploadpack.allowAnySHA1InWant", "true")
    base = commit(origin, "base", **{"a.txt": "a\n", "b.txt": "b\n"})
    heads = []
    for name, files in (
        ("one", {"a.txt": "one\n"}),
        ("two", second or {"b.txt": "two\n"}),
    ):
        git(origin, "checkout", "-q", "-b", name, base)
        heads.append(commit(origin, name, **files))
    git(origin, "checkout", "-q", "-b", "squashed", base)
    trees = []
    for head in heads:
        if git(origin, "merge", "--squash", "-q", head, check=False).returncode:
            break
        git(origin, "commit", "-q", "-m", "squash", "--no-gpg-sign")
        trees.append(git_out(origin, "rev-parse", "HEAD^{tree}"))
    url = f"file://{origin}"
    git(tmp_path, "clone", "-q", "--single-branch", "-b", "master", url, "checkout")
    return tmp_path / "checkout", base, heads, trees


def _pull(head, state="open", head_repo=REPO_NAME) -> JsonObject:
    return {"state": state, "head": {"sha": head, "repo": {"full_name": head_repo}}}


def _stack(checkout, base, pulls, tested):
    """`stack_batch` for members #1 and #2; (its records, what it says)."""

    def get(path: str) -> JsonValue:
        answer = pulls[int(path.rsplit("/", 1)[1]) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer

    return tested_tree.stack_batch(get, REPO_NAME, [1, 2], base, tested, cwd=checkout)


def _records(numbers, heads, trees):
    return [
        tested_tree.Record(*record)
        for record in zip(numbers, heads, trees, strict=True)
    ]


def test_a_batch_answers_each_members_stacked_tree_for_its_head(tmp_path):
    checkout, base, heads, trees = _batch(tmp_path)
    records, told = _stack(checkout, base, [_pull(h) for h in heads], trees[-1])
    assert records == _records([1, 2], heads, trees)
    assert told == f"stacked #1 {heads[0][:8]}, #2 {heads[1][:8]}"


@pytest.mark.parametrize(
    ("case", "why"),
    [
        ("another-tree", "and the run tested"),
        ("fork", "nothing: #2 is not an open pull request from a branch of this"),
        ("closed", "nothing: #1 is not an open pull request from a branch of this"),
        ("conflict", "nothing: #2 does not merge onto the run's base"),
        ("unreadable", "stacking failed: OSError"),
        ("malformed", "stacking failed: ValueError: pull.head:"),
        ("unfetchable", "stacking failed: CalledProcessError"),
    ],
)
def test_a_batch_the_gate_refuses_or_cannot_rebuild_answers_no_record(
    tmp_path, case, why
):
    second = {"a.txt": "two\n"} if case == "conflict" else None
    checkout, base, heads, trees = _batch(tmp_path, second)
    pulls: list[JsonValue | Exception] = [_pull(h) for h in heads]
    tested = trees[-1]
    if case == "another-tree":
        # The run tested the first member alone, so the batch is not the stack it names.
        tested = trees[0]
    elif case == "fork":
        pulls[1] = _pull(heads[1], head_repo="fork/r")
    elif case == "closed":
        pulls[0] = _pull(heads[0], state="closed")
    elif case == "unreadable":
        pulls[1] = OSError("down")
    elif case == "malformed":
        pulls[1] = {"state": "open", "head": heads[1]}
    elif case == "unfetchable":
        pulls[1] = _pull("f" * 40)
    records, told = _stack(checkout, base, pulls, tested)
    assert records == []
    assert why in told


def _main_records(tmp_path, monkeypatch, body, pulls, base, tested) -> str:
    """Run `stack-batch` in the cwd with this body; the `records=` value it wrote."""
    output = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv(tested_tree.BODY_ENV, body)
    argv = ["stack-batch", "--repo", REPO_NAME, "--base", base, "--tested-tree", tested]

    def get(path: str) -> JsonValue:
        return pulls[int(path.rsplit("/", 1)[1]) - 1]

    assert tested_tree.main(argv, get) == 0
    (line,) = output.read_text().splitlines()
    name, _, value = line.partition("=")
    assert name == "records"
    return value


def test_main_answers_the_records_of_the_batch_its_body_names_and_exits_zero(
    tmp_path, monkeypatch, capsys
):
    checkout, base, heads, trees = _batch(tmp_path)
    monkeypatch.chdir(checkout)
    body = "A batch.\n\nMembers: #1 #2\n"
    pulls = [_pull(h) for h in heads]
    records = _main_records(tmp_path, monkeypatch, body, pulls, base, trees[-1])
    assert records == f"1:{heads[0]}:{trees[0]} 2:{heads[1]}:{trees[1]}"
    assert "stacked #1" in capsys.readouterr().out


def test_a_batch_that_overruns_its_budget_answers_no_record_and_says_why(
    tmp_path, monkeypatch, capsys
):
    """A slow API ends inside the script, so the step's log says why nothing was recorded."""
    output = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv(tested_tree.BODY_ENV, "Members: #1 #2\n")
    argv = ["stack-batch", "--repo", REPO_NAME, "--base", SQUASH, "--tested-tree", TREE]

    def hung(_path: str) -> JsonValue:
        time.sleep(30)
        return {}

    assert tested_tree.main(argv, hung, budget_s=1) == 0
    assert output.read_text() == "records=\n"
    assert "stacking failed: TimeoutError" in capsys.readouterr().out


@pytest.mark.parametrize("ahead_merged", [True, False])
def test_a_batch_stacked_on_another_records_its_own_members_once_that_one_merged(
    tmp_path, monkeypatch, capsys, ahead_merged
):
    """#2's batch was stacked on #1's, so its run tested the tree that holds both."""
    checkout, base, heads, trees = _batch(tmp_path)
    monkeypatch.chdir(checkout)
    ahead = {**_pull(heads[0], state="closed"), "merged": ahead_merged}
    body = "Members: #2\nStacked on: #1\n"
    pulls = [ahead, _pull(heads[1])]
    records = _main_records(tmp_path, monkeypatch, body, pulls, base, trees[-1])
    told = capsys.readouterr().out
    if ahead_merged:
        assert records == f"2:{heads[1]}:{trees[1]}"
        assert told.startswith(f"stacked #2 {heads[1][:8]}")
    else:
        assert records == "" and "nothing: #1 is not an open pull request" in told
