#!/usr/bin/env python3
"""Run github-ruleset-drift.sh for real against a stubbed GitHub and its stderr recorded.

Exercised rather than pattern-matched, for the reason the repo keeps relearning: what breaks in
a drift check is its BRANCHING — which conditions report up, which report down, and whether an
unreachable source is distinguishable from a healthy one. A textual guard sees none of that, and
a check that reports "no drift" when it could not look is the exact failure this script exists to
prevent (see a-deadman-is-not-a-failure-report).

Every case below drives the real script through `_ruleset_drift.run`, which repoints only the
check library the script sources and `curl`.
"""

import json

import pytest
from _helpers import REPO as REPO_ROOT
from _ruleset_drift import (
    ACTIONS_APP_ID,
    ANONYMOUS_PRIVATE_REPO,
    BRANCH_RULESET_ID,
    DECLARED,
    DOTFILES,
    FENCE_BYPASS,
    FENCE_EXCLUDE,
    FENCE_RULESET_ID,
    FORK_APPROVAL,
    RENOVATE_EXCLUDE,
    REPO,
    RESTRICTIONS,
    branch_ruleset_body,
    fence_ruleset,
    restriction_ruleset,
    ruleset_body,
    run,
    textfile_series,
)


def test_matching_ruleset_is_clean(tmp_path):
    """The accepting half: live set equals the declared set, enforcement active -> up."""
    rc, status, msg = run(tmp_path, curl_body=ruleset_body(DECLARED))
    assert rc == 0
    assert status == "up"
    assert "matches the declared set" in msg
    assert msg.startswith("repo public; ")
    assert "ruleset 20912512 requires a PR with 0 approving reviews" in msg
    assert (
        f"ruleset {FENCE_RULESET_ID} restricts every branch except "
        f"{', '.join(FENCE_EXCLUDE)}" in msg
    )


def test_a_clean_run_writes_an_up_textfile_with_the_tile_deadline(tmp_path):
    """M6 batch B3: the verdict reaches the textfile collector."""
    rc, status, _ = run(tmp_path, curl_body=ruleset_body(DECLARED))
    series = textfile_series(tmp_path, "github-ruleset-drift")
    assert (rc, status) == (0, "up")
    assert series["homelab_check_success"] == "1"
    assert series["homelab_check_deadline_seconds"] == "90000"
    assert int(series["homelab_check_last_run_timestamp_seconds"]) > 0


def test_a_drifted_ruleset_writes_a_down_textfile(tmp_path):
    """The failing half: the same run with a context removed writes success 0."""
    rc, status, _ = run(tmp_path, curl_body=ruleset_body(DECLARED[:-1]))
    assert (rc, status) == (1, "down")
    assert (
        textfile_series(tmp_path, "github-ruleset-drift")["homelab_check_success"]
        == "0"
    )


def test_a_missing_pull_request_rule_is_flagged(tmp_path):
    """Without it, a token that can update master pushes to it with no PR at all."""
    rc, status, msg = run(tmp_path, curl_body=ruleset_body(DECLARED, approvals=None))
    assert (rc, status) == (1, "down")
    assert "ruleset 20912512 has no pull_request rule" in msg


def test_a_required_review_is_flagged(tmp_path):
    """Auto-merge never applies a bypass, so one required review blocks every armed PR."""
    rc, status, msg = run(tmp_path, curl_body=ruleset_body(DECLARED, approvals=1))
    assert (rc, status) == (1, "down")
    assert "requires 1 approving reviews (declared 0)" in msg


def test_a_removed_context_is_flagged(tmp_path):
    """The dangerous direction: a required check dropped in the UI stops gating merges."""
    dropped = DECLARED[-1]
    rc, status, msg = run(tmp_path, curl_body=ruleset_body(DECLARED[:-1]))
    assert rc == 1
    assert status == "down"
    assert "DRIFTED" in msg
    assert dropped in msg
    # Named in the no-longer-required half, not the newly-required one.
    assert msg.index("no-longer-required") < msg.index(dropped)


def test_an_added_context_is_flagged(tmp_path):
    """The other direction: something now required that this repo does not declare."""
    rc, status, msg = run(tmp_path, curl_body=ruleset_body([*DECLARED, "new gate"]))
    assert rc == 1
    assert status == "down"
    assert "newly-required" in msg
    assert "new gate" in msg


def test_an_unreachable_api_reports_unverified_not_clean(tmp_path):
    """The failure this check exists to avoid being: silence read as a pass.

    A fetch that never happened must never produce "no drift". It reports DOWN and says the gate
    is UNVERIFIED, which is a different claim from "the gate is wrong".
    """
    rc, status, msg = run(tmp_path, curl_rc=7, curl_body="")
    assert rc == 1
    assert status == "down"
    assert "UNVERIFIED" in msg
    assert "DRIFTED" not in msg


def _journal(tmp_path):
    path = tmp_path / "stderr.out"
    return path.read_text().splitlines() if path.exists() else []


def test_a_clean_run_reaches_the_journal(tmp_path):
    """The accepting half of the journal line: a clean run logs its verdict, not only a failed one.

    Without this line a clean run leaves no trace on the host and a verify-by of "confirmed green
    from its journal" cannot be met.
    """
    run(tmp_path, curl_body=ruleset_body(DECLARED))
    lines = _journal(tmp_path)
    assert len(lines) == 1
    assert lines[0].startswith("status=up ")
    assert "matches the declared set" in lines[0]


def test_a_down_run_reaches_the_journal_with_its_reason(tmp_path):
    """The rejecting half: a DOWN logs the same reason the textfile verdict carries."""
    run(tmp_path, curl_body=ruleset_body(DECLARED[1:]))
    lines = _journal(tmp_path)
    assert len(lines) == 1
    assert lines[0].startswith("status=down ")
    assert "DRIFTED" in lines[0]


def test_a_200_that_is_not_a_ruleset_is_a_bad_fetch(tmp_path):
    """A truncated body or an error object must not read as "every check was removed"."""
    rc, status, msg = run(tmp_path, curl_body='{"message":"Not Found"}')
    assert rc == 1
    assert status == "down"
    assert "bad fetch" in msg
    assert "UNVERIFIED" in msg


@pytest.mark.parametrize("visibility", ["private", "internal"])
def test_a_repo_that_is_not_public_names_visibility(tmp_path, visibility):
    """GitHub enforces no ruleset on a private repo on the free plan, while every ruleset still
    reads `active`. Each ruleset body here is clean, so only the repo read can say so."""
    rc, status, msg = run(
        tmp_path,
        curl_body=ruleset_body(DECLARED),
        repo_body=json.dumps({"full_name": REPO, "visibility": visibility}),
    )
    assert rc == 1
    assert status == "down"
    assert f"repo is {visibility}: rulesets are not enforced" in msg
    assert "bad fetch" not in msg


def test_an_anonymous_not_found_names_visibility_not_a_bad_fetch(tmp_path):
    """No token, so a private repo answers 404 `Not Found`."""
    rc, status, msg = run(
        tmp_path, curl_body=ruleset_body(DECLARED), repo_body=ANONYMOUS_PRIVATE_REPO
    )
    assert rc == 1
    assert status == "down"
    assert "most likely private" in msg
    assert "bad fetch" not in msg


def test_a_repo_body_with_no_visibility_is_a_bad_fetch(tmp_path):
    """Any other body is not evidence of a private repo, so it must not claim one."""
    rc, status, msg = run(
        tmp_path,
        curl_body=ruleset_body(DECLARED),
        repo_body='{"message":"Bad gateway"}',
    )
    assert rc == 1
    assert status == "down"
    assert "bad fetch, UNVERIFIED" in msg
    assert "private" not in msg


@pytest.mark.parametrize(("pin", "shown"), [(None, "none"), (12345, "12345")])
def test_a_context_not_pinned_to_github_actions_is_flagged(tmp_path, pin, shown):
    """An unpinned context, or one pinned to another app, accepts a status from any writer."""
    context = DECLARED[1]
    rc, status, msg = run(
        tmp_path, curl_body=ruleset_body(DECLARED, pins={context: pin})
    )
    assert (rc, status) == (1, "down")
    assert (
        f"not pinned to GitHub Actions (app {ACTIONS_APP_ID}): [{context}={shown} ]"
        in msg
    )


def test_zero_required_contexts_is_flagged(tmp_path):
    """A well-formed ruleset that requires nothing: every merge gate is open."""
    rc, status, msg = run(tmp_path, curl_body=ruleset_body([]))
    assert rc == 1
    assert status == "down"
    assert "NO status checks" in msg


@pytest.mark.parametrize("enforcement", ["evaluate", "disabled"])
def test_inactive_enforcement_is_flagged(tmp_path, enforcement):
    """Contexts can all be present while the ruleset enforces none of them."""
    rc, status, msg = run(
        tmp_path, curl_body=ruleset_body(DECLARED, enforcement=enforcement)
    )
    assert rc == 1
    assert status == "down"
    assert enforcement in msg


@pytest.mark.parametrize(
    ("override", "covers"),
    [
        (
            {"conditions": {"ref_name": {"include": ["refs/heads/x"], "exclude": []}}},
            "[branch refs/heads/x]",
        ),
        (
            {
                "conditions": {
                    "ref_name": {
                        "include": ["refs/heads/master"],
                        "exclude": ["refs/heads/master"],
                    }
                }
            },
            "[!refs/heads/master branch refs/heads/master]",
        ),
        ({"target": "tag"}, "[refs/heads/master tag]"),
        ({"conditions": None}, "[branch]"),
    ],
    ids=["another branch", "master excluded", "tags", "no conditions"],
)
def test_a_ci_gate_that_covers_other_refs_is_flagged(tmp_path, override, covers):
    rc, status, msg = run(tmp_path, curl_body=ruleset_body(DECLARED, **override))
    assert (rc, status) == (1, "down")
    assert f"ruleset 20912512 covers {covers}, declared" in msg


def test_a_missing_renovate_exclusion_is_flagged(tmp_path):
    """The rejecting half of the branch-ruleset arm: merge gate clean, exclusion absent -> down.

    With `renovate/**` under the deletion and non_fast_forward rules, Renovate can neither
    delete a merged branch nor rebase it, so the next PR reuses a SHA that already carries a
    green verdict and automerges empty."""
    rc, status, msg = run(
        tmp_path,
        curl_body=ruleset_body(DECLARED),
        branch_body=branch_ruleset_body(exclude=()),
    )
    assert rc == 1
    assert status == "down"
    assert f"ruleset {BRANCH_RULESET_ID} does not exclude {RENOVATE_EXCLUDE}" in msg


def test_a_narrower_exclusion_is_not_the_exclusion(tmp_path):
    """`refs/heads/renovate/*` is one level; the app's branches nest. Literal match only."""
    rc, status, msg = run(
        tmp_path,
        curl_body=ruleset_body(DECLARED),
        branch_body=branch_ruleset_body(exclude=("refs/heads/renovate/*",)),
    )
    assert rc == 1
    assert status == "down"
    assert "does not exclude" in msg


def test_an_unreachable_branch_ruleset_reports_unverified_not_clean(tmp_path):
    """Merge gate fetched and clean, branch ruleset fetch fails -> down UNVERIFIED, never up."""
    rc, status, msg = run(
        tmp_path,
        curl_body=ruleset_body(DECLARED),
        branch_body="",
    )
    # An empty body parses to no `.enforcement`, which is the bad-fetch branch.
    assert rc == 1
    assert status == "down"
    assert f"ruleset {BRANCH_RULESET_ID}" in msg
    assert "UNVERIFIED" in msg


def _actor(actor_type, actor_id, mode="pull_request"):
    return {"actor_id": actor_id, "actor_type": actor_type, "bypass_mode": mode}


ADMIN = _actor("RepositoryRole", 5)


def _fence_conditions(include=("~ALL",), exclude=tuple(FENCE_EXCLUDE)):
    return {"ref_name": {"include": list(include), "exclude": list(exclude)}}


ALWAYS = [_actor("RepositoryRole", 5, "always"), _actor("Integration", 2740, "always")]

# Each way the fence can let the agent's account push outside its prefix.
FENCE_DRIFT = {
    "switched to evaluate": (
        {"enforcement": "evaluate"},
        ["enforcement is 'evaluate'"],
    ),
    "narrowed to master": (
        {"conditions": _fence_conditions(include=["refs/heads/master"])},
        ["no longer covers ~ALL"],
    ),
    "an operator branch opened": (
        {"conditions": _fence_conditions(exclude=[*FENCE_EXCLUDE, "refs/heads/fix-*"])},
        ["exclusions DRIFTED", "newly-open-to-the-agent:[refs/heads/fix-* ]"],
    ),
    "the agent's own prefix dropped": (
        {"conditions": _fence_conditions(exclude=[])},
        [f"no-longer-excluded:[{' '.join(FENCE_EXCLUDE)} ]"],
    ),
    "updates no longer restricted": (
        {"rules": [{"type": "creation"}, {"type": "deletion"}]},
        ["no longer restricts [update ]"],
    ),
    "the agent's account added": (
        {"bypass_actors": [*ALWAYS, _actor("User", 356237609, "always")]},
        ["newly-allowed:[User:356237609:always ]"],
    ),
    "a body that is not a ruleset": (
        {"enforcement": None},
        ["response had no .enforcement", "UNVERIFIED"],
    ),
    "an anonymous read": ({"bypass_actors": None}, ["UNVERIFIED"]),
}


@pytest.mark.parametrize("case", sorted(FENCE_DRIFT))
def test_a_weakened_fence_is_flagged(tmp_path, case):
    overrides, expected = FENCE_DRIFT[case]
    fence = json.dumps(fence_ruleset(**overrides))
    rc, status, msg = run(tmp_path, curl_body=ruleset_body(DECLARED), fence_body=fence)
    assert (rc, status) == (1, "down")
    assert f"ruleset {FENCE_RULESET_ID}" in msg
    for fragment in expected:
        assert fragment in msg


def test_a_bypass_actor_on_the_ci_gate_is_flagged(tmp_path):
    """land.sh's direct merge applies a bypass, so an actor here merges an un-CI'd PR."""
    rc, status, msg = run(
        tmp_path, curl_body=ruleset_body(DECLARED, bypass_actors=[ADMIN])
    )
    assert (rc, status) == (1, "down")
    assert "ruleset 20912512 bypass actors DRIFTED" in msg
    assert "newly-allowed:[RepositoryRole:5:pull_request ]" in msg


def test_an_anonymous_read_of_the_ci_gate_is_unverified(tmp_path):
    """An anonymous read still judges the contexts; it cannot vouch for the bypass list."""
    rc, status, msg = run(
        tmp_path, curl_body=ruleset_body(DECLARED, bypass_actors=None)
    )
    assert (rc, status) == (1, "down")
    assert "ruleset 20912512 returned no bypass_actors list (null)" in msg
    assert "DRIFTED" not in msg


def _defaults():
    import yaml

    return yaml.safe_load(
        (REPO_ROOT / "hosts/components/github-checks/defaults/main.yml").read_text()
    )


def test_the_fence_ruleset_fixture_matches_the_role_defaults(tmp_path):
    defaults = _defaults()
    assert defaults["github_ruleset_bypass_actors"] == []
    assert defaults["github_ruleset_include"] == ["refs/heads/master"]
    assert defaults["github_ruleset_required_approvals"] == 0
    assert defaults["github_fence_ruleset_id"] == FENCE_RULESET_ID
    assert defaults["github_fence_ruleset_exclude"] == FENCE_EXCLUDE
    assert sorted(defaults["github_fence_ruleset_bypass_actors"]) == FENCE_BYPASS


def test_the_branch_ruleset_fixture_matches_the_role_defaults(tmp_path):
    """Same honesty check as below, for the second ruleset's id and pattern."""
    defaults = _defaults()
    assert defaults["github_branch_ruleset_id"] == BRANCH_RULESET_ID
    assert defaults["github_branch_ruleset_renovate_exclude"] == RENOVATE_EXCLUDE


def test_the_declared_set_matches_the_role_defaults(tmp_path):
    """DECLARED above is a fixture; the deployed list lives in defaults. Keep them honest.

    Not a tautology: this is the one assertion that ties the cases above to the real config, so a
    context added to defaults without a thought about the comparison shows up here.
    """
    defaults = _defaults()
    assert defaults["github_actions_app_id"] == ACTIONS_APP_ID
    assert defaults["github_expected_ruleset_contexts"] == DECLARED, (
        "github_expected_ruleset_contexts drifted from this test's fixture — if the "
        "ruleset genuinely changed, update both; the monitor compares this list against GitHub"
    )


MASTER, DOTFILES_MAIN, DOTFILES_TAGS = sorted(RESTRICTIONS)

# Each way an update restriction can stop guarding its refs while still reading active.
RESTRICTION_DRIFT = {
    "master switched to evaluate": (
        MASTER,
        {"enforcement": "evaluate"},
        "enforcement is 'evaluate', not active",
    ),
    "main moved off the branch target": (
        DOTFILES_MAIN,
        {"target": "push"},
        "targets 'push', not branch",
    ),
    "master narrowed to another branch": (
        MASTER,
        {"conditions": {"ref_name": {"include": ["refs/heads/main"], "exclude": []}}},
        "covers [refs/heads/main], declared [refs/heads/master]",
    ),
    "a tag pattern excluded": (
        DOTFILES_TAGS,
        {
            "conditions": {
                "ref_name": {"include": ["~ALL"], "exclude": ["refs/tags/v*"]}
            }
        },
        "covers [!refs/tags/v* ~ALL], declared [~ALL]",
    ),
    "updates no longer restricted on main": (
        DOTFILES_MAIN,
        {"rules": [{"type": "deletion"}]},
        "rules [deletion], declared [update]",
    ),
    "the agent's account allowed onto master": (
        MASTER,
        {
            "bypass_actors": [
                *restriction_ruleset(MASTER)["bypass_actors"],
                {"actor_id": 356237609, "actor_type": "User", "bypass_mode": "always"},
            ]
        },
        "newly-allowed:[User:356237609:always ]",
    ),
    "an anonymous read of the tag restriction": (
        DOTFILES_TAGS,
        {"bypass_actors": None},
        "bypass list UNVERIFIED",
    ),
}


@pytest.mark.parametrize("case", sorted(RESTRICTION_DRIFT))
def test_a_weakened_update_restriction_is_flagged(tmp_path, case):
    ruleset_id, overrides, expected = RESTRICTION_DRIFT[case]
    rc, status, msg = run(
        tmp_path,
        curl_body=ruleset_body(DECLARED),
        restriction_bodies={
            ruleset_id: json.dumps(restriction_ruleset(ruleset_id, **overrides))
        },
    )
    assert (rc, status) == (1, "down")
    assert f"ruleset {ruleset_id}" in msg
    assert expected in msg


def test_a_clean_run_names_every_update_restriction(tmp_path):
    rc, status, msg = run(tmp_path, curl_body=ruleset_body(DECLARED))
    assert (rc, status) == (0, "up")
    assert f"ruleset {MASTER} restricts refs/heads/master on {REPO}" in msg
    assert f"ruleset {DOTFILES_MAIN} restricts refs/heads/main on {DOTFILES}" in msg
    assert f"ruleset {DOTFILES_TAGS} restricts ~ALL on {DOTFILES}" in msg


def test_a_private_dotfiles_repo_is_flagged(tmp_path):
    """A free-plan private repo's rulesets read active and enforce nothing."""
    rc, status, msg = run(
        tmp_path,
        curl_body=ruleset_body(DECLARED),
        dotfiles_body=json.dumps({"full_name": DOTFILES, "visibility": "private"}),
    )
    assert (rc, status) == (1, "down")
    assert f"repo {DOTFILES} reads 'private', not public" in msg


def test_a_weaker_fork_approval_policy_is_flagged(tmp_path):
    """Under any other policy a returning outside author's fork runs workflows unapproved."""
    rc, status, msg = run(
        tmp_path,
        curl_body=ruleset_body(DECLARED),
        fork_approval_body=json.dumps({"approval_policy": "first_time_contributors"}),
    )
    assert (rc, status) == (1, "down")
    assert f"under 'first_time_contributors', declared {FORK_APPROVAL}" in msg


def test_an_unreachable_fork_approval_read_is_unverified_not_clean(tmp_path):
    """Every ruleset read succeeded, so only this arm stands between the failed read and an up."""
    rc, status, msg = run(
        tmp_path, curl_body=ruleset_body(DECLARED), fork_approval_rc=7
    )
    assert (rc, status) == (1, "down")
    assert "failed to fetch the fork approval policy" in msg


def test_a_fork_approval_read_without_admin_is_unverified(tmp_path):
    """GitHub shows the policy only to an admin token, so an error body is not a clean read."""
    rc, status, msg = run(
        tmp_path,
        curl_body=ruleset_body(DECLARED),
        fork_approval_body='{"message":"Must have admin rights to Repository."}',
    )
    assert (rc, status) == (1, "down")
    assert "Must have admin rights" in msg
    assert "UNVERIFIED" in msg


def test_the_update_restriction_fixtures_match_the_role_defaults(tmp_path):
    declared = {
        rs["id"]: rs for rs in _defaults()["github_update_restriction_rulesets"]
    }
    assert sorted(declared) == sorted(RESTRICTIONS)
    for ruleset_id, live in RESTRICTIONS.items():
        rs = declared[ruleset_id]
        assert (rs["repo"], rs["target"]) == (live["repo"], live["target"])
        assert sorted(rs["include"]) == sorted(live["include"])
        assert sorted(rs["rules"]) == sorted(live["rules"])
        assert sorted(rs["bypass"]) == sorted(live["bypass"])
