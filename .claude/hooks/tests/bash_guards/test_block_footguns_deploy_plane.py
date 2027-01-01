#!/usr/bin/env python3
"""Tests for `block-footguns` rule 7, the deploy plane's verdicts.

Each verdict has a case table that runs through the hook's own `decide`, so a case proves the
dispatch as well as the rule. A tag move is denied, a `PROD_DIGEST` write asks the operator,
and a `DEPLOY_HOLD` write or a read of either variable passes.

Run: uv run pytest .claude/hooks
"""

import pytest
from _hook_testing import load_hook

_mod = load_hook("block-footguns")

_REPO = "-R DanielH2018/server"


@pytest.mark.parametrize(
    "command",
    [
        "flux tag artifact oci://ghcr.io/danielh2018/homelab-manifests:sha-1 --tag prod",
        "crane tag ghcr.io/danielh2018/homelab-manifests:sha-1 prod",
        "oras tag ghcr.io/danielh2018/homelab-manifests:sha-1 prod",
    ],
)
def test_a_tag_move_is_denied(command):
    decision, reason = _mod.decide(command)
    assert decision == "deny"
    assert "only the promote workflow's `tag` job moves it" in reason


@pytest.mark.parametrize(
    "command",
    [
        f"gh variable set PROD_DIGEST --body sha256:00 {_REPO}",
        "gh variable delete PROD_DIGEST",
        "gh api --method=DELETE repos/DanielH2018/server/actions/variables/PROD_DIGEST",
        "gh api repos/DanielH2018/server/actions/variables --field=name=prod_digest",
        "gh api repos/DanielH2018/server/actions/variables -fname=PROD_DIGEST -fvalue=x",
    ],
)
def test_a_prod_digest_write_asks(command):
    decision, reason = _mod.decide(command)
    assert decision == "ask"
    assert reason.startswith("PROD_DIGEST is written by the promote workflow")


@pytest.mark.parametrize(
    "command",
    [
        f"gh variable set DEPLOY_HOLD --body volume-revert {_REPO}",
        f"gh variable set DEPLOY_HOLD --body none {_REPO}",
        f"gh variable delete DEPLOY_HOLD {_REPO}",
        "gh api -X PATCH repos/DanielH2018/server/actions/variables/DEPLOY_HOLD -f value=x",
        f"gh variable get DEPLOY_HOLD {_REPO}",
        f"gh variable list {_REPO}",
        "gh variable set SOME_OTHER --body none",
        "gh api repos/DanielH2018/server/actions/variables/DEPLOY_HOLD",
        "gh api -X GET repos/DanielH2018/server/actions/variables/PROD_DIGEST",
        "gh api -X GET repos/DanielH2018/server/actions/variables -fname=DEPLOY_HOLD",
        "flux push artifact oci://ghcr.io/o/a:sha-1 --path out",
        "crane digest ghcr.io/o/a:prod",
        "grep -rn 'gh variable set DEPLOY_HOLD --body none' docs",
    ],
)
def test_a_hold_write_and_the_reads_pass(command):
    """The must-pass half: no gate asks about a hold, and every read or near miss passes."""
    assert _mod.decide(command) == (None, None)


def test_a_deny_in_one_stage_beats_an_ask_in_another():
    command = "gh variable delete PROD_DIGEST && crane tag ghcr.io/o/a:sha-1 prod"
    assert _mod.decide(command)[0] == "deny"
