"""Tests for the readers behind the deploy, landing and issue-claiming fragments."""

from pathlib import Path

import pytest

from docs.fragments_lib import fragments_deploy as fd
from lib.repo_paths import REPO


def test_enum_members_rejects_a_class_the_module_does_not_define():
    with pytest.raises(KeyError):
        fd.enum_members(REPO / fd.LAND_OUTCOME, "NoSuchEnum")


def test_land_next_rows_name_the_cause_or_exit_code_behind_each_next_step():
    rows = fd.land_next_rows(REPO / fd.LAND_OUTCOME, {"LAND_GAVE_UP": 75})
    steps = {(verdict, when): action for verdict, when, action, _ in rows}
    assert steps[("settled", "")] == "done"
    assert steps[("deploy-failed", "promote-held")] == "wait:landing-clear"
    assert steps[("refused", "exit 75")] == "rerun"


def _lock_tree(root: Path, *, unit_exec: str) -> Path:
    """A minimal tree holding one unit template."""
    unit_dir = root / fd.HOST_COMPONENTS / "ticker" / "units"
    unit_dir.mkdir(parents=True)
    (unit_dir / "tick.service.j2").write_text(unit_exec)
    return root


def test_tree_lock_holders_skips_a_unit_that_does_not_wrap_flock(tmp_path):
    root = _lock_tree(
        tmp_path, unit_exec="Environment=LOCK={{ server_git_tree_lock }}\n"
    )
    assert fd.tree_lock_holders(root) == []


def test_tree_lock_holders_in_the_real_tree_include_every_known_job():
    jobs = {h["job"] for h in fd.tree_lock_holders()}
    assert "homelab-checkout-sync.service" in jobs
