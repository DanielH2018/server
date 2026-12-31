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
    DECLARED,
    DOTFILES,
    FENCE,
    FENCE_EXCLUDE,
    FORK_APPROVAL,
    GATE,
    REPO,
    RULESETS,
    SETTINGS,
    merge_gate,
    ruleset,
    run,
    textfile_series,
)


def test_matching_rulesets_are_clean(tmp_path):
    """The accepting half: every ruleset live as declared -> up."""
    rc, status, msg = run(tmp_path)
    assert (rc, status) == (0, "up"), msg
    assert msg.startswith(
        f"repo public; {len(RULESETS)} rulesets active and as declared"
    )
    series = textfile_series(tmp_path, "github-ruleset-drift")
    assert series["homelab_check_success"] == "1"


def test_a_removed_context_is_flagged(tmp_path):
    """The dangerous direction: a required check dropped in the UI stops gating merges."""
    dropped = DECLARED[-1]
    rc, status, msg = run(tmp_path, {GATE: merge_gate(DECLARED[:-1])})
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
    rc, status, msg = run(tmp_path, curl_rc=7)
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
    rc, status, msg = run(tmp_path, {GATE: merge_gate(pins={context: pin})})
    assert (rc, status) == (1, "down")
    assert (
        f"not pinned to GitHub Actions (app {ACTIONS_APP_ID}): [{context}={shown} ]"
        in msg
    )


def test_a_required_review_is_flagged(tmp_path):
    """Nobody is asked to review, so one required approval would hold every merge."""
    rc, status, msg = run(tmp_path, {GATE: merge_gate(approvals=1)})
    assert (rc, status) == (1, "down")
    assert f"ruleset {GATE} requires 1 approving reviews (declared 0)" in msg


def _refs(include, exclude=()):
    return {"conditions": {"ref_name": {"include": include, "exclude": list(exclude)}}}


def _rules(*types):
    return {"rules": [{"type": rule} for rule in types]}


AGENT = {"actor_id": 356237609, "actor_type": "User", "bypass_mode": "always"}
DEFAULT, MASTER, DOTFILES_MAIN, DOTFILES_TAGS = sorted(set(RULESETS) - {GATE, FENCE})

# Each way a ruleset can stop holding what it is declared to hold.
DRIFT = {
    "the gate disabled": (
        GATE,
        {"enforcement": "disabled"},
        "enforcement is 'disabled', not active",
    ),
    "the gate moved to tags": (GATE, {"target": "tag"}, "targets 'tag', not branch"),
    "the gate with no conditions": (
        GATE,
        {"conditions": None},
        "covers [], declared [refs/heads/master]",
    ),
    "the gate with no pull_request rule": (
        GATE,
        _rules("required_signatures", "required_status_checks"),
        "declared [pull_request required_signatures required_status_checks]",
    ),
    # `refs/heads/renovate/*` is one level and the app's branches nest.
    "a narrower renovate exclusion": (
        DEFAULT,
        _refs(["~ALL"], ["refs/heads/renovate/*", "refs/heads/worktree-claude+**"]),
        "covers [!refs/heads/renovate/* !refs/heads/worktree-claude+** ~ALL]",
    ),
    "a fence narrowed to master": (
        FENCE,
        _refs(["refs/heads/master"], FENCE_EXCLUDE),
        "covers [!refs/heads/master !refs/heads/worktree-claude+** refs/heads/master]",
    ),
    "an operator branch opened": (
        FENCE,
        _refs(["~ALL"], [*FENCE_EXCLUDE, "refs/heads/fix-*"]),
        "covers [!refs/heads/fix-* !refs/heads/master",
    ),
    "a fence that no longer restricts updates": (
        FENCE,
        _rules("creation", "deletion"),
        "rules [creation deletion], declared [creation deletion update]",
    ),
    "the agent's account past the fence": (
        FENCE,
        {"bypass_actors": [*ruleset(FENCE)["bypass_actors"], AGENT]},
        "newly-allowed:[User:356237609:always ]",
    ),
    "a bypass actor dropped from master": (
        MASTER,
        {"bypass_actors": ruleset(MASTER)["bypass_actors"][:1]},
        "no-longer-allowed:[Integration:2740:always ]",
    ),
    "an added rule on main": (
        DOTFILES_MAIN,
        _rules("update", "deletion"),
        "rules [deletion update], declared [update]",
    ),
    "a tag pattern excluded": (
        DOTFILES_TAGS,
        _refs(["~ALL"], ["refs/tags/v*"]),
        "covers [!refs/tags/v* ~ALL], declared [~ALL]",
    ),
}


@pytest.mark.parametrize("case", DRIFT)
def test_a_changed_ruleset_is_flagged(tmp_path, case):
    ruleset_id, overrides, expected = DRIFT[case]
    clean = merge_gate() if ruleset_id == GATE else ruleset(ruleset_id)
    rc, status, msg = run(tmp_path, {ruleset_id: {**clean, **overrides}})
    assert (rc, status) == (1, "down")
    assert f"ruleset {ruleset_id}" in msg
    assert expected in msg


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"bypass_actors": None}, "returned no bypass_actors list (null)"),
        ({"enforcement": None}, "response had no .enforcement"),
    ],
    ids=["an anonymous read", "a body that is not a ruleset"],
)
def test_an_unreadable_ruleset_is_unverified_not_drifted(tmp_path, overrides, expected):
    rc, status, msg = run(tmp_path, {GATE: {**merge_gate(), **overrides}})
    assert (rc, status) == (1, "down")
    assert f"ruleset {GATE}" in msg
    assert expected in msg
    assert "UNVERIFIED" in msg
    assert "DRIFTED" not in msg


def test_a_private_dotfiles_repo_is_flagged(tmp_path):
    """A free-plan private repo's rulesets read active and enforce nothing."""
    rc, status, msg = run(
        tmp_path,
        dotfiles_body=json.dumps({"full_name": DOTFILES, "visibility": "private"}),
    )
    assert (rc, status) == (1, "down")
    assert f"repo {DOTFILES} reads 'private', not public" in msg


def test_a_weaker_fork_approval_policy_is_flagged(tmp_path):
    """Under any other policy a returning outside author's fork runs workflows unapproved."""
    rc, status, msg = run(
        tmp_path,
        fork_approval_body=json.dumps({"approval_policy": "first_time_contributors"}),
    )
    assert (rc, status) == (1, "down")
    assert f"under 'first_time_contributors', declared {FORK_APPROVAL}" in msg


def test_an_unreachable_fork_approval_read_is_unverified_not_clean(tmp_path):
    """Every ruleset read succeeded, so only this arm stands between the failed read and an up."""
    rc, status, msg = run(tmp_path, fork_approval_rc=7)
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
        setting_bodies={(REPO, path): answer},
    )
    assert (rc, status) == (1, "down")
    assert f"{REPO} gave no readable {path}" in msg
    assert "UNVERIFIED" in msg
    assert "DRIFTED" not in msg
