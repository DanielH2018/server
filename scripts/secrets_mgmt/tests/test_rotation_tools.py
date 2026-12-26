"""Tests for the injectable boundaries in scripts/secrets_mgmt/rotation_tools.py.

Run: uv run pytest scripts/secrets_mgmt/tests/test_rotation_tools.py
"""

from pathlib import Path

import pytest

from secrets_mgmt import secret_rotation as sr
from secrets_mgmt.rotation_tools import (
    REGISTRY_FILE,
    RotationTools,
    load_registry,
    save_registry,
)
from secrets_mgmt.secrets_lib.registry_model import RegistryError


def test_the_committed_registry_saves_back_byte_for_byte(tmp_path):
    """A load and save of the live file changes nothing, so `sync` and `record` diff cleanly."""
    path = tmp_path / "reg.yml"
    save_registry(load_registry(REGISTRY_FILE), str(path))
    assert path.read_text() == Path(REGISTRY_FILE).read_text()


@pytest.mark.parametrize(
    ("row", "named"),
    [
        ("{tier: assisted, last_rotated: '2026-13-01'}", "last_rotated"),
        ("{tier: assisted, last_rotated: 'soon'}", "last_rotated"),
        ("{tier: assisted, rotated: '2026-01-01'}", "unknown field(s) rotated"),
        ("{tier: 365}", "tier"),
        ("assisted", "a row is a mapping"),
    ],
)
def test_a_malformed_row_fails_at_load_naming_the_row(tmp_path, row, named):
    path = tmp_path / "reg.yml"
    path.write_text(f"entries:\n  bad_tok: {row}\n")
    with pytest.raises(RegistryError, match=r"^bad_tok: .*") as raised:
        load_registry(str(path))
    assert named in str(raised.value)


def test_the_default_tier_table_is_the_one_secret_rotation_assigns():
    """`gen_doc_fragments` AST-reads the literal in `secret_rotation.py`, which imports this module."""
    assert RotationTools().tier_days == sr.TIER_DAYS
