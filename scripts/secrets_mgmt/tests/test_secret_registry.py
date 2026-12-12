"""Tests for the registry logic in scripts/secrets_mgmt/secrets_lib/secret_registry.py.

Seeding, reconciliation, due dates and drift — all of it pure over a `Registry`, so every test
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
    is_record,
    record_names,
    registry_drift,
    seed_last_rotated,
    stagger_span,
    sync,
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


# ── staggered seeding ───────────────────────────────────────────────────────
def test_seed_is_deterministic():
    today = dt.date(2026, 6, 11)
    assert seed_last_rotated("x_push_token", "assisted", today) == seed_last_rotated(
        "x_push_token", "assisted", today
    )


def test_seed_never_immediately_overdue_and_within_window():
    today = dt.date(2026, 6, 11)
    # Explicit tiers: `external` is set by a registry edit, never by `classify`.
    for name, tier in (
        ("a_push_token", "assisted"),
        ("b_push_token", "assisted"),
        ("grafana_admin_password", "assisted"),
        ("cloudflare_dns_token", "external"),
    ):
        seeded, cadence = (
            seed_last_rotated(name, tier, today),
            DEFAULT_TIER_DAYS[tier],
        )
        assert seeded is not None and cadence is not None, f"{name} has no cadence"
        due = due_date(name, Entry(tier, seeded))
        assert due is not None
        assert due > today  # not overdue at registration
        assert due <= today + dt.timedelta(days=cadence)  # within one cadence


def test_ignore_and_no_date_tiers_have_no_seed():
    assert seed_last_rotated("authelia_user", "ignore", dt.date(2026, 6, 11)) is None


def test_seeds_spread_due_dates_no_single_day_pileup():
    today = dt.date(2026, 6, 11)
    names = ["mb_%d_push_token" % i for i in range(20)]
    due = []
    cadence = DEFAULT_TIER_DAYS["assisted"]
    assert cadence is not None
    for n in names:
        seeded = seed_last_rotated(n, "assisted", today)
        assert seeded is not None
        due.append(due_date(n, Entry("assisted", seeded)))
    # 20 assisted secrets must not all fall on the same day — expect many distinct due dates.
    assert len(set(due)) >= 12


# Accept/reject pair: the second half proves the stagger-free formula piles up, so a stagger that
# stopped applying would not read green.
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


def test_same_day_batch_without_the_stagger_piles_up_is_flagged():
    """The red proof: the pre-fix formula on the same batch gives one due date for all 30."""
    cadence = DEFAULT_TIER_DAYS["assisted"]
    assert cadence is not None
    unstaggered = {ROTATED_ON + dt.timedelta(days=cadence) for _ in BATCH}
    assert len(unstaggered) == 1, (
        "the pre-fix formula no longer piles up — retire this pair"
    )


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


# ── audit ───────────────────────────────────────────────────────────────────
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


def test_audit_ignores_tiers_without_a_cadence():
    today = dt.date(2026, 6, 11)
    reg = _reg(("authelia_user", "ignore", None))
    res = audit(today=today, reg=reg)
    assert res["all"] == []


def test_due_date_pinned_uses_long_cadence():
    entry = Entry("pinned", dt.date(2026, 1, 1))
    due = due_date("authelia_storage_key", entry)
    assert due is not None
    assert (
        dt.date(2026, 1, 1) + dt.timedelta(days=730 - 61)
        <= due
        <= dt.date(2026, 1, 1) + dt.timedelta(days=730)
    )


def test_due_date_is_none_for_a_tier_without_a_cadence():
    entry = Entry("ignore", dt.date(2026, 1, 1))
    assert due_date("authelia_user", entry) is None


# ── sync ────────────────────────────────────────────────────────────────────
def test_sync_adds_missing_and_preserves_existing():
    today = dt.date(2026, 6, 11)
    reg = _reg(("kept_push_token", "assisted", "2026-05-05"))
    added, _dropped, _stale = sync(reg, ["kept_push_token", "new_push_token"], today)
    assert added == ["new_push_token"]
    assert reg.entries["kept_push_token"].last_rotated == dt.date(
        2026, 5, 5
    )  # untouched
    assert reg.entries["new_push_token"].tier == "assisted"


def test_sync_reports_stale_registry_entries():
    today = dt.date(2026, 6, 11)
    reg = _reg(("gone_push_token", "assisted", "2026-05-05"))
    _added, dropped, stale = sync(reg, [], today)
    assert (dropped, stale) == ([], ["gone_push_token"])
    assert "gone_push_token" in reg.entries


def test_sync_deletes_the_row_of_a_departed_retired_key():
    today = dt.date(2026, 6, 11)
    reg = _reg(("gone_push_token", "assisted", "2026-05-05"))
    _added, dropped, stale = sync(
        reg, [], today, retired=frozenset({"gone_push_token"})
    )
    assert (dropped, stale) == (["gone_push_token"], [])
    assert reg.entries == {}


def test_sync_preserves_a_manual_tier_override():
    today = dt.date(2026, 6, 11)
    # Operator downgraded a push token to ignore — sync must not reclassify it.
    reg = _reg(("special_push_token", "ignore", None))
    sync(reg, ["special_push_token"], today)
    assert reg.entries["special_push_token"].tier == "ignore"


# ── registry drift (the `audit --check` CI gate) ─────────────────────────────
def test_registry_drift_detects_missing_and_stale():
    missing, stale = registry_drift({"a", "b"}, {"b", "c"})
    assert missing == ["c"]  # in secrets.yml, not the registry (forgot `sync`)
    assert stale == ["a"]  # in the registry, secret removed from secrets.yml


def test_registry_drift_clean_when_in_sync():
    assert registry_drift({"a", "b"}, {"a", "b"}) == ([], [])


# ── `source: record` ──────────────────────────────────────────


def test_sync_preserves_the_record_source_field():
    """`sync` adds only what is missing, so a hand-set `source: record` survives every run."""
    today = dt.date(2026, 6, 11)
    reg = parse_registry(
        {
            "entries": {
                "bazarr_api_key": {
                    "tier": "assisted",
                    "last_rotated": "2026-01-01",
                    "source": "record",
                }
            }
        }
    )
    sync(reg, ["bazarr_api_key", "new_push_token"], today)
    assert reg.entries["bazarr_api_key"].source == "record"
    assert reg.entries["new_push_token"].source is None, (
        "a freshly seeded entry must not be presumed a record"
    )


def test_is_record_reads_only_the_exact_marker():
    reg = parse_registry(
        {
            "entries": {
                "a": {"tier": "assisted", "source": "record"},
                "b": {"tier": "assisted"},
                "c": {"tier": "assisted", "source": "repo"},
            }
        }
    )
    assert is_record(reg, "a") is True
    assert is_record(reg, "b") is False
    assert is_record(reg, "c") is False
    assert is_record(reg, "missing") is False
    assert record_names(reg) == ["a"]


def test_the_live_registry_marks_exactly_the_three_record_keys():
    """Keys a rotation can find inert: authelia derives its hash from the live
    Secret and prefers it, the tree only reads bazarr_api_key (monitor-bridge
    and the bazarr providers check) and never writes it to Bazarr, and nothing
    in the tree reads promote_token (the GitHub repository secret holds the
    credential)."""
    # fact: k8s/roles/flux/CLAUDE.md#`PROMOTE_TOKEN` and the GitHub App credentials rotate operator-only, and each reaches the cluster differently
    assert record_names(load_registry(str(REGISTRY))) == [
        "authelia_password",
        "bazarr_api_key",
        "promote_token",
    ]
