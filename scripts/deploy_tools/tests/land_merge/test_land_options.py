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


@pytest.mark.parametrize("flag", ["--pr", "--regate"])
@pytest.mark.parametrize("value", ["", "#7", "seven"])
def test_a_pr_number_that_is_not_digits_is_a_usage_error(flag, value):
    with pytest.raises(SystemExit) as exc:
        options.parse_args([flag, value], "d")
    assert exc.value.code == exit_codes.USAGE_ERROR


def test_an_abbreviated_flag_is_rejected_rather_than_silently_resolved():
    """An unknown flag is rejected outright: `--sin x` is `land: unknown
    argument '--sin'`. argparse's default abbreviation matching would instead silently
    resolve `--sin` to `--since`."""
    with pytest.raises(SystemExit) as exc:
        options.parse_args(["--pr", "7", "--sin", "abc123"], "d")
    assert exc.value.code == 64


@pytest.mark.parametrize(("value", "batch"), [("0", False), ("1", True), (None, True)])
def test_a_landing_forms_a_batch_unless_land_batch_is_0(monkeypatch, value, batch):
    if value is not None:
        monkeypatch.setenv("LAND_BATCH", value)
    assert options.parse_args(["--pr", "7"], "d").batch is batch


def test_a_setting_the_asking_host_sent_and_that_did_not_arrive_is_refused(
    monkeypatch, capsys
):
    monkeypatch.setenv(
        options.SENT_KNOBS_ENV, "LAND_REQUIRE_AUTHOR,LAND_APPROVAL_PATHS"
    )
    monkeypatch.setenv("LAND_REQUIRE_AUTHOR", "app/renovate")
    monkeypatch.setenv("LAND_APPROVAL_PATHS", "")
    with pytest.raises(SystemExit) as exc:
        options.parse_args(["--pr", "7"], "d")
    assert exc.value.code == exit_codes.USAGE_ERROR
    assert "sent LAND_APPROVAL_PATHS, which did not arrive" in capsys.readouterr().err
    monkeypatch.setenv("LAND_APPROVAL_PATHS", "/etc/claude-land/approval-paths")
    assert options.parse_args(["--pr", "7"], "d").policy_active


def test_every_setting_a_landing_reads_is_one_another_host_sends():
    named = {v for k, v in vars(options).items() if k.endswith("_ENV")}
    assert named - {options.SENT_KNOBS_ENV} == set(options.ENV_KNOBS)
