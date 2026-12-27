"""Argument parsing, and the landing policy a caller sets in the environment.

Run: uv run pytest scripts/deploy_tools/tests/land_merge/test_land_options.py
"""

import pytest

from deploy_tools.land_lib import options
from lib import exit_codes


def test_land_require_author_names_the_only_author_arm_merge_accepts(monkeypatch):
    """renovate-agent.service sets it; the agent's landings inherit it."""
    monkeypatch.setenv("LAND_REQUIRE_AUTHOR", "app/renovate")
    assert options.parse_args(["--pr", "7"], "d").require_author == "app/renovate"


def test_land_require_head_pins_the_head_and_unset_pins_none(monkeypatch):
    monkeypatch.setenv("LAND_REQUIRE_HEAD", "c" * 40)
    assert options.parse_args(["--pr", "7"], "d").require_head == "c" * 40
    monkeypatch.setenv("LAND_REQUIRE_HEAD", "")
    o = options.parse_args(["--pr", "7"], "d")
    assert o.require_head is None and not o.policy_active


@pytest.mark.parametrize(("value", "required"), [("1", True), (None, False)])
def test_land_require_approval_makes_a_landing_need_one(monkeypatch, value, required):
    if value is not None:
        monkeypatch.setenv("LAND_REQUIRE_APPROVAL", value)
    o = options.parse_args(["--pr", "7"], "d")
    assert (o.require_approval, o.policy_active) == (required, required)


@pytest.mark.parametrize("value", ["abc1234", "C" * 40, "c" * 41])
def test_a_require_head_that_is_no_full_sha_is_a_usage_error(monkeypatch, value):
    monkeypatch.setenv("LAND_REQUIRE_HEAD", value)
    with pytest.raises(SystemExit) as exc:
        options.parse_args(["--pr", "7"], "d")
    assert exc.value.code == exit_codes.USAGE_ERROR


def test_an_abbreviated_flag_is_rejected_rather_than_silently_resolved():
    """An unknown flag is rejected outright: `--su x` is `land: unknown
    argument '--su'`. argparse's default abbreviation matching would instead silently
    resolve `--su` to `--subject` and `--sin` to `--since`."""
    with pytest.raises(SystemExit) as exc:
        options.parse_args(["--pr", "7", "--su", "text"], "d")
    assert exc.value.code == 64


@pytest.mark.parametrize(("value", "batch"), [("0", False), ("1", True), (None, True)])
def test_a_landing_forms_a_batch_unless_land_batch_is_0(monkeypatch, value, batch):
    if value is not None:
        monkeypatch.setenv("LAND_BATCH", value)
    assert options.parse_args(["--pr", "7"], "d").batch is batch
