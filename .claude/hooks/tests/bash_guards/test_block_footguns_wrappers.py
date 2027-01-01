#!/usr/bin/env python3
"""Metamorphic property tests for the footgun guard: a wrapper never changes the verdict.

A command `problem()` refuses stays refused, with the same message, once it is joined to other
stages, prefixed by a shell keyword or wrapped in a command substitution, up to three wrappers
deep. A harmless command stays allowed under the same wrappers. gh's short form of a command
gets the verdict of its full form.

Run: uv run pytest .claude/hooks/tests/bash_guards/test_block_footguns_wrappers.py
"""

from _hook_testing import load_hook
from hypothesis import given
from hypothesis import strategies as st
from lib.repo_paths import REPO

_mod = load_hook("block-footguns")

# One command per rule in `_RULES`; each rule judges a stage alone, reading no file and no cwd.
_DENIED = {
    "rollout_restart_problem": "kubectl rollout restart deploy/x",
    "remote_git_problem": "ssh daniel-pi0 'git status'",
    "burst_public_hostname_problem": "ab -n 100 https://sonarr.daniel-hunter.com/",
    "issue_create_by_hand_problem": "gh issue create --title x",
    "tag_move_problem": "crane tag ghcr.io/o/a:sha-1 prod",
    "ci_dispatch_on_master_problem": "gh workflow run ci.yml --ref master",
    "pyright_without_slot_problem": "uv run pyright",
}

# gh's short form of a command a rule names in full, and that full form.
_GH_ALIASES = {
    "gh issue new --title x": "gh issue create --title x",
    "gh pr new --title x": "gh pr create --title x",
    "gh variable remove PROD_DIGEST": "gh variable delete PROD_DIGEST",
}

_ALLOWED = (
    "gh issue artifact new",
    "kubectl rollout status deploy/x",
    "kubectl get pods -n homelab",
    "ssh daniel-server 'cd /home/ubuntu/server; git status'",
    "gh issue list",
    "ab -n 100 https://sonarr.local.daniel-hunter.com/",
    "echo hi",
    "uv run python scripts/dev/run_slot.py -- pyright",
)

_WRAPPERS = (
    "true ; {}",
    "true && {}",
    "false || {}",
    "echo ok | {}",
    "true\n{}",
    "{} && true",
    "echo $({})",
    'echo "$({})"',
    "echo `{}`",
    "! {}",
    "time {}",
    "command {}",
    "if {}; then :; fi",
    "if true; then {}; fi",
    "if false; then :; elif {}; then :; fi",
    "while true; do\n{}\ndone",
    "while {}; do :; done",
    "until {}; do sleep 1; done",
    "  {}  ",
)


def _wrap(command: str, wrappers: list[str]) -> str:
    for wrapper in wrappers:
        # A backtick inside backticks needs escaping, which no real command relies on.
        if "`" in wrapper and "`" in command:
            continue
        command = wrapper.format(command)
    return command


_WRAPPER_CHAINS = st.lists(st.sampled_from(_WRAPPERS), max_size=3)


def test_every_rule_has_a_denied_shape():
    assert set(_DENIED) == {rule.__name__ for rule in _mod._RULES}
    for command in _DENIED.values():
        assert _mod.problem(command), command
        assert _mod.could_fire(command), command


def test_a_footgun_in_single_quotes_is_only_text():
    assert _mod.problem("echo '$(kubectl rollout restart deploy/x)'") is None


@given(st.sampled_from(sorted(_DENIED.values())), _WRAPPER_CHAINS)
def test_a_wrapped_footgun_is_still_refused(bare, wrappers):
    assert _mod.problem(_wrap(bare, wrappers)) == _mod.problem(bare)


@given(st.sampled_from(_ALLOWED), _WRAPPER_CHAINS)
def test_a_wrapped_harmless_command_stays_allowed(command, wrappers):
    assert _mod.problem(_wrap(command, wrappers)) is None


@given(st.sampled_from(sorted(_GH_ALIASES)), _WRAPPER_CHAINS)
def test_a_gh_alias_gets_the_verdict_of_its_full_form(short, wrappers):
    """`gh pr create` is judged only in a checkout whose landing marks drafts ready."""
    verdict = _mod.decide(_wrap(short, wrappers), cwd=str(REPO))
    assert verdict == _mod.decide(_wrap(_GH_ALIASES[short], wrappers), cwd=str(REPO))
    assert verdict != (None, None)
