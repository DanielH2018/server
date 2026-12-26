"""Tests for the registry logic in scripts/secrets_mgmt/secrets_lib/secret_registry.py.

Reconciliation, due dates and drift — all of it pure over a `Registry`, so every test
builds its own registry rather than reading the committed one. The cadence table comes from
`rotation_tools.DEFAULT_TIER_DAYS`, which
`test_the_default_tier_table_is_the_one_secret_rotation_assigns` holds equal to the literal
`secret_rotation.py` publishes.

Run: uv run pytest scripts/secrets_mgmt/tests/test_secret_registry.py
"""

import datetime as dt
from pathlib import Path

from secrets_mgmt.secrets_lib.secret_registry import (
    audit,
    due_date,
    record_names,
    registry_drift,
    stagger_span,
    sync,
    unknown_tiers,
)
from secrets_mgmt.rotation_tools import DEFAULT_TIER_DAYS, REGISTRY_FILE, load_registry
from secrets_mgmt.secrets_lib.registry_model import Entry, parse_registry

REGISTRY = Path(REGISTRY_FILE)


def _reg(*entries):
    return parse_registry(
        {
            "entries": {
                name: {"tier": tier, "last_rotated": lr} for name, tier, lr in entries
            }
        }
    )


BATCH = ["mb_%d_push_token" % i for i in range(30)]
ROTATED_ON = dt.date(2026, 9, 5)  # one commit changed every name in the batch


def test_same_day_batch_rotation_fans_due_dates_out_is_clean():
    """A batch rotation must not collapse the tier onto one due date.

    `advance_last_rotated` snaps every secret one commit changed to that commit's date, so
    `last_rotated` is identical across a batch. The spread has to come from the cadence, not from the stamp.
    """
    due = [due_date(n, Entry("assisted", ROTATED_ON)) for n in BATCH]
    assert len(set(due)) >= 10, "30 secrets rotated on one day share too few due dates"
    busiest = max(due.count(d) for d in set(due))
    assert busiest <= 5, "%d of 30 still land on one day" % busiest


def test_stagger_only_ever_pulls_a_due_date_earlier():
    """The cadence in docs/deploy/secret-rotation.md is a ceiling, so the stagger may only subtract.

    Adding to it would extend a published cadence and could flip an existing OVERDUE green.
    """
    for tier, cadence in DEFAULT_TIER_DAYS.items():
        if not cadence:
            continue
        for n in BATCH:
            d = due_date(n, Entry(tier, ROTATED_ON))
            assert d is not None
            naive = ROTATED_ON + dt.timedelta(days=cadence)
            assert naive - dt.timedelta(days=stagger_span(cadence)) <= d <= naive


def test_an_internal_secret_never_comes_due_and_is_a_known_tier():
    reg = _reg(
        ("old_db_password", "internal", "2020-01-01"),
        ("old_api_key", "assisted", "2020-01-01"),
    )
    res = audit(reg, dt.date(2026, 6, 11))
    assert [row[0] for row in res["all"]] == ["old_api_key"]
    assert unknown_tiers(reg) == []


def test_audit_flags_overdue():
    today = dt.date(2026, 6, 11)
    reg = _reg(
        ("old_push_token", "assisted", "2025-01-01"),  # long overdue
        ("fresh_push_token", "assisted", "2026-06-01"),  # fine
    )
    res = audit(reg, today)
    overdue_names = [r[0] for r in res["overdue"]]
    assert "old_push_token" in overdue_names
    assert "fresh_push_token" not in overdue_names
    assert res["by_tier"].get("assisted") == 1


def test_sync_adds_missing_and_preserves_existing():
    """A name nothing recognises gets `assisted`, the tier whose audit asks for a rotation."""
    today = dt.date(2026, 6, 11)
    reg = _reg(("kept_push_token", "assisted", "2026-05-05"))
    new = ["new_app_password", "new_push_token"]
    added, _dropped = sync(reg, ["kept_push_token", *new], today)
    assert added == new
    assert reg.entries == {
        "kept_push_token": Entry("assisted", dt.date(2026, 5, 5)),
        **dict.fromkeys(new, Entry("assisted", today)),
    }


def test_sync_preserves_a_row_an_operator_edited():
    reg = parse_registry(
        {
            "entries": {
                "key": {
                    "tier": "pinned",
                    "last_rotated": "2026-01-01",
                    "source": "record",
                }
            }
        }
    )
    sync(reg, ["key"], dt.date(2026, 6, 11))
    assert reg.entries == {"key": Entry("pinned", dt.date(2026, 1, 1), "record")}


def test_registry_drift_detects_missing_and_stale():
    missing, stale = registry_drift({"a", "b"}, {"b", "c"})
    assert missing == ["c"]
    assert stale == ["a"]


def test_the_live_registry_marks_exactly_the_two_record_keys():
    """Keys a rotation can find inert: authelia derives its hash from the live
    Secret and prefers it, and nothing in the tree reads promote_token (the GitHub repository secret holds the
    credential)."""
    # fact: k8s/roles/flux/CLAUDE.md#`PROMOTE_TOKEN` and the GitHub App credentials rotate operator-only, and each reaches the cluster differently
    assert record_names(load_registry(str(REGISTRY))) == [
        "authelia_password",
        "promote_token",
    ]
