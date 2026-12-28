#!/usr/bin/env python3
"""Run github-ruleset-drift.sh for real against a stubbed GitHub and its stderr recorded.

What breaks in a drift check is its branching: which conditions report up, which report down, and
whether an unreachable source is distinguishable from a healthy one.

Every case below drives the real script through `_ruleset_drift.run`, which repoints only the
check library the script sources and `curl`.
"""

import json

import pytest
from _ruleset_drift import (
    ACTIONS_APP_ID,
    BRANCH_RULESET_ID,
    DECLARED,
    DOTFILES,
    FENCE_EXCLUDE,
    FENCE_RULESET_ID,
    FORK_APPROVAL,
    RENOVATE_EXCLUDE,
    REPO,
    RESTRICTIONS,
    SETTINGS,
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
    series = textfile_series(tmp_path, "github-ruleset-drift")
    assert series["homelab_check_success"] == "1"


def test_a_missing_pull_request_rule_is_flagged(tmp_path):
    """Without it, a token that can update master pushes to it with no PR at all."""
    rc, status, msg = run(tmp_path, curl_body=ruleset_body(DECLARED, approvals=None))
    assert (rc, status) == (1, "down")
    assert "ruleset 20912512 has no pull_request rule" in msg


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
    series = textfile_series(tmp_path, "github-ruleset-drift")
    assert series["homelab_check_success"] == "0"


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


# `refs/heads/renovate/*` is one level and the app's branches nest, so only the literal match counts.
@pytest.mark.parametrize(
    "exclude", [(), ("refs/heads/renovate/*",)], ids=["absent", "narrower"]
)
def test_a_missing_renovate_exclusion_is_flagged(tmp_path, exclude):
    """With `renovate/**` under the deletion and non_fast_forward rules, Renovate can neither
    delete a merged branch nor rebase it, so the next PR reuses a SHA that already carries a
    green verdict and automerges empty."""
    rc, status, msg = run(
        tmp_path,
        curl_body=ruleset_body(DECLARED),
        branch_body=branch_ruleset_body(exclude=exclude),
    )
    assert (rc, status) == (1, "down")
    assert f"ruleset {BRANCH_RULESET_ID} does not exclude {RENOVATE_EXCLUDE}" in msg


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


# One changed answer per setting, and the value its message must name.
DRIFTED_SETTINGS = {
    "an added collaborator": (
        REPO,
        "collaborators",
        [*SETTINGS[REPO]["collaborators"], {"login": "extra", "role_name": "write"}],
        "live-only:[write=2 ] declared-only:[write=1 ]",
    ),
    "a raised role": (
        DOTFILES,
        "collaborators",
        [
            {**who, "role_name": "admin"} if who["login"] == "helper" else who
            for who in SETTINGS[DOTFILES]["collaborators"]
        ],
        "live-only:[admin=2 write=1 ] declared-only:[admin=1 write=2 ]",
    ),
    "a deploy key": (REPO, "keys", [{"title": "new key"}], "live-only:[new key ]"),
    "a webhook": (DOTFILES, "hooks", [{"id": 1}], "live-only:[webhooks=1 ]"),
    "any action allowed": (
        REPO,
        "actions/permissions",
        {"allowed_actions": "all", "sha_pinning_required": True},
        "live-only:[allowed_actions=all ]",
    ),
    "no SHA pinning": (
        REPO,
        "actions/permissions",
        {"allowed_actions": "selected", "sha_pinning_required": False},
        "live-only:[sha_pinning_required=false ]",
    ),
    "a writing workflow token": (
        REPO,
        "actions/permissions/workflow",
        {"default_workflow_permissions": "write"},
        "live-only:[default_workflow_permissions=write ]",
    ),
    "a new secret": (
        DOTFILES,
        "actions/secrets",
        {"total_count": 1, "secrets": [{"name": "NEW_SECRET"}]},
        "live-only:[NEW_SECRET ]",
    ),
}


@pytest.mark.parametrize("case", DRIFTED_SETTINGS)
def test_a_changed_repository_setting_is_flagged(tmp_path, case):
    repo, path, answer, named = DRIFTED_SETTINGS[case]
    rc, status, msg = run(
        tmp_path,
        curl_body=ruleset_body(DECLARED),
        setting_bodies={(repo, path): json.dumps(answer)},
    )
    assert (rc, status) == (1, "down")
    assert f"{repo} {path} DRIFTED" in msg
    assert named in msg
    # A collaborator's login never reaches the message.
    assert not any(login in msg for login in ("owner", "agent", "helper", "extra"))


@pytest.mark.parametrize("answer", ['{"message": "Not Found"}', ""])
@pytest.mark.parametrize("path", SETTINGS[REPO])
def test_an_unreadable_repository_setting_is_unverified(tmp_path, path, answer):
    """An empty list is a clean answer for some of these, so a failed read must not pass as one."""
    rc, status, msg = run(
        tmp_path,
        curl_body=ruleset_body(DECLARED),
        setting_bodies={(REPO, path): answer},
    )
    assert (rc, status) == (1, "down")
    assert f"{REPO} gave no readable {path}" in msg
    assert "UNVERIFIED" in msg
    assert "DRIFTED" not in msg
