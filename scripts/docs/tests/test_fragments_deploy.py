"""Tests for the reader behind the landing fragment."""

import pytest

from docs.fragments_lib import fragments_deploy as fd
from lib.repo_paths import REPO


def test_enum_members_rejects_a_class_the_module_does_not_define():
    with pytest.raises(KeyError):
        fd.enum_members(REPO / fd.LAND_OUTCOME, "NoSuchEnum")


def test_land_next_rows_name_the_cause_or_exit_code_behind_each_next_step():
    rows = fd.land_next_rows(REPO / fd.LAND_OUTCOME, {"LAND_GAVE_UP": 75})
    steps = {(verdict, when): action for verdict, when, action, _ in rows}
    todo = {(verdict, when): text for verdict, when, _, text in rows}
    assert "DEPLOY_HOLD holds promotion" in todo[("deploy-failed", "promote-held")]
    assert "conflicts with master" in todo[("merge-conflict", "")]
    assert steps[("settled", "")] == "done"
    assert steps[("deploy-failed", "promote-held")] == "wait:landing-clear"
    assert steps[("refused", "exit 75")] == "rerun"
