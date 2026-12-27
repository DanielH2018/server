#!/usr/bin/env python3
"""The agent user signs and pushes as its own GitHub account, and only with its own token.

The claude-code host component gives `claude` a signing key, a git config and
gh's token for the claudemachineacct1 machine account. Each test pins one leg: a commit that does
not carry the account's noreply address is not attributed to it, an unsigned one never reads
Verified, and a token that reaches anywhere but the agent's 0600 file is one an operator session
or a log could read.

Run: uv run pytest hosts/tests/claude_code/test_agent_github_identity.py
"""

import re

from _agent_package import agent_setup_script
from _helpers import REPO
from _setup_render import render_component_text
from dev.fanout_lib.account import running_account
from dev.fanout_lib.target import branch_name
from lib.worktree_owner import WORKTREE_PREFIX_ENV
from lib import yaml_fast
from lib.git_testing import git
from lib.json_types import as_object

COMPONENT = REPO / "hosts" / "components" / "claude-code" / "component.yml"


def test_the_token_file_is_the_agents_alone_and_the_operator_only_traverses_its_directory(
    tmp_path,
) -> None:
    component: dict = as_object(
        yaml_fast.safe_load(COMPONENT.read_text()), "component.yml"
    )
    (output,) = [o for o in component["outputs"] if o["path"].endswith("gh/hosts.yml")]
    assert (output["owner"], output["group"], output["mode"]) == (
        "claude",
        "ubuntu",
        "0600",
    )
    assert output["keys"] == ["claude_code_agent_gh_token"]
    # The operator's group traverses to stat the token file; it never lists or reads.
    for flag, mode in ((True, "0710"), (False, "0700")):
        setup = agent_setup_script(
            tmp_path / str(flag), claude_code_agent_operator_read=flag
        )
        assert f'dir {mode} "$home/.config/gh"' in setup


def git_config(rendered: str, tmp_path, key: str) -> list[str]:
    path = tmp_path / "gitconfig"
    path.write_text(rendered)
    # check=False: --get-all exits 1 on a missing key, and the comparison names which one.
    out = git(tmp_path, "config", "--file", str(path), "--get-all", key, check=False)
    return out.stdout.splitlines()


def test_git_signs_every_commit_as_the_machine_account(tmp_path) -> None:
    rendered = render_component_text("claude-code", "agent-gitconfig.j2")
    expect = {
        "user.name": ["claudemachineacct1"],
        # The noreply address carries the account's numeric id, which is what GitHub matches.
        "user.email": ["356237609+claudemachineacct1@users.noreply.github.com"],
        "user.signingkey": ["/var/lib/claude/.ssh/git_signing_ed25519"],
        "gpg.format": ["ssh"],
        "gpg.ssh.allowedsignersfile": ["/var/lib/claude/.config/git/allowed_signers"],
        "commit.gpgsign": ["true"],
        "tag.gpgsign": ["true"],
        "credential.https://github.com.helper": [
            "",
            "!/usr/bin/gh auth git-credential",
        ],
    }
    assert {key: git_config(rendered, tmp_path, key) for key in expect} == expect


def fence_lets_push(branch: str) -> bool:
    """Whether a branch falls in one of the agent branch fence's exclusions."""
    defaults: dict = as_object(
        yaml_fast.safe_load(
            (REPO / "hosts/components/github-checks/defaults/main.yml").read_text()
        ),
        "defaults/main.yml",
    )
    globs = defaults["github_fence_ruleset_exclude"]
    assert globs, "the fence declares no exclusions"
    return any(
        re.fullmatch(re.escape(g).replace(r"\*\*", ".*"), f"refs/heads/{branch}")
        for g in globs
    )


def test_a_fanout_the_agent_launches_names_batch_branches_the_fence_lets_it_push() -> (
    None
):
    """`fanout.py place` names its branches itself, so the profile's prefix must reach it."""
    profile = render_component_text("claude-code", "agent-user-profile.j2")
    found = re.findall(rf"^export {WORKTREE_PREFIX_ENV}=(\S+)$", profile, re.M)
    assert found == ["claude"], f"no single {WORKTREE_PREFIX_ENV} export in:\n{profile}"
    branch = branch_name("3618", running_account({WORKTREE_PREFIX_ENV: found[0]}))
    assert branch == "worktree-claude+fanout-3618"
    assert fence_lets_push(branch)


def test_a_fanout_without_the_prefix_keeps_the_operators_branch_outside_the_fence() -> (
    None
):
    branch = branch_name("3618", running_account({}))
    assert branch == "worktree-fanout-3618"
    assert not fence_lets_push(branch)
