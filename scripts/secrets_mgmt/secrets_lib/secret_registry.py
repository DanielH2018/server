"""Pure logic over the rotation registry: seeding, reconciliation, due dates and drift.

Every function here takes the registry as a `registry_model.Registry` and returns a value or
mutates it — none of them read or write the file. `RotationTools.load_registry` /
`.save_registry` own the file, so the CLI can be driven end-to-end without touching disk.

Cadence arrives as a `tier_days` mapping, defaulting to `rotation_tools.DEFAULT_TIER_DAYS`.
`secret_rotation.py` spells the same table out as a literal because
`scripts/docs/gen_doc_fragments.py` AST-reads it from that file; nothing here may import the
entry point, so it reads the seam module's copy instead.
"""

import datetime as dt
import hashlib
from collections.abc import Mapping


from secrets_mgmt.git_dates import RETIRED
from secrets_mgmt.secrets_lib.secret_classify import classify
from secrets_mgmt.rotation_tools import DEFAULT_TIER_DAYS
from secrets_mgmt.secrets_lib.registry_model import Entry, Registry


def _stable_offset(name: str, span: int) -> int:
    """Deterministic 0..span-1 from the name — spreads seed dates so due-dates fan out."""
    if span <= 0:
        return 0
    return int(hashlib.sha256(name.encode()).hexdigest(), 16) % span


def stagger_span(days: int) -> int:
    """Days of pull-earlier stagger `due_date` applies to a `days`-cadence tier."""
    return max(14, days // 12)


def seed_last_rotated(
    name: str, tier: str, today: dt.date, tier_days: Mapping = DEFAULT_TIER_DAYS
) -> dt.date | None:
    """A staggered seed date.

    `due = seed + cadence - stagger` lands in [today+span+2, today+cadence], so nothing is
    overdue at registration and the due-dates are spread across the window. The seed span
    leaves room for `due_date`'s own stagger — both subtract, so the seed reserves 2*span.
    """
    days = tier_days[tier]
    if not days:
        return None
    span = stagger_span(days)
    offset = _stable_offset(name, days - 2 * span)
    return today - dt.timedelta(days=offset)


def sync(
    reg: Registry,
    names: list[str],
    today: dt.date,
    tier_days: Mapping = DEFAULT_TIER_DAYS,
    *,
    retired: frozenset[str] = RETIRED,
) -> tuple[list[str], list[str], list[str]]:
    """Reconcile the registry with the live secret names, in place.

    Adds each missing secret with its classified tier and a staggered seed date, and deletes
    the row of each name that left secrets.yml and is listed in `retired`. A departed name
    that is not retired keeps its row and is reported stale: a `RENAMED_FROM` source must
    survive until `record` moves it to its new name, and an unlisted departure is a mistake.

    Returns:
      (added, dropped, stale): `added` in the order of `names`, the other two sorted.
    """
    entries = reg.entries
    added = []
    for name in names:
        if name not in entries:
            tier = classify(name)
            entries[name] = Entry(tier, seed_last_rotated(name, tier, today, tier_days))
            added.append(name)
    live = set(names)
    gone = sorted(n for n in entries if n not in live)
    dropped = [n for n in gone if n in retired]
    for name in dropped:
        del entries[name]
    stale = [n for n in gone if n not in retired]
    return added, dropped, stale


def due_date(
    name: str, entry: Entry, tier_days: Mapping = DEFAULT_TIER_DAYS
) -> dt.date | None:
    """The date `name`'s secret comes due, or None when its tier has no cadence.

    The cadence carries a deterministic per-name stagger, and `name` is a required
    positional argument so that no caller can drop it and silently un-stagger the tier.
    Seeding staggers `last_rotated` once, at registration; that alone does not survive a
    rotation, because `advance_last_rotated` moves every secret one commit changed to that
    commit's date. A batch event would otherwise collapse a whole tier onto one due-date and re-stamp the
    cluster intact every cycle. Staggering here instead makes the spread a property of the
    cadence, so it is re-derived after every rotation however `last_rotated` was set.

    The stagger only ever SUBTRACTS. `days` is the cadence published in
    `docs/deploy/secret-rotation.md` and the `secret-tiers` fragment, so a secret must never come
    due later than `last_rotated + days`; pulling it earlier stays inside that promise.
    """
    days = tier_days.get(entry.tier)
    if not days or entry.last_rotated is None:
        return None
    # A salted hash domain: reusing the seed offset unsalted would correlate the two subtractions
    # instead of compounding the spread.
    offset = _stable_offset("due:" + name, stagger_span(days))
    return entry.last_rotated + dt.timedelta(days=days - offset)


def audit(
    reg: Registry, today: dt.date, tier_days: Mapping = DEFAULT_TIER_DAYS
) -> dict:
    """Returns {overdue: [...], soon: [...], by_tier: {...}} sorted by urgency."""
    rows = []
    for name, entry in reg.entries.items():
        d = due_date(name, entry, tier_days)
        if d is None:
            continue
        rows.append((name, entry.tier, d, (d - today).days))
    rows.sort(key=lambda r: r[3])
    overdue = [r for r in rows if r[3] < 0]
    soon = [r for r in rows if 0 <= r[3] <= 14]
    by_tier: dict[str, int] = {}
    for _, tier, _, days_left in rows:
        if days_left < 0:
            by_tier[tier] = by_tier.get(tier, 0) + 1
    return {"overdue": overdue, "soon": soon, "by_tier": by_tier, "all": rows}


# DECIDED: the registry tracks SOPS keys only; a hand-added non-SOPS name reads as stale, fails
# cmd_audit and every secrets PR, and no tier value rescues it.
def unknown_tiers(reg: Registry, tier_days: Mapping = DEFAULT_TIER_DAYS) -> list[str]:
    """Registry rows whose tier `tier_days` has no entry for, sorted.

    `due_date` returns None for such a row, so `audit` would skip it silently and nothing
    would ever report it due.
    """
    return sorted(
        name for name, entry in reg.entries.items() if entry.tier not in tier_days
    )


def registry_drift(registered: set, present: set) -> tuple[list, list]:
    """Pure registry-vs-secrets.yml drift.

    Returns (missing, stale):
      missing = in secrets.yml but NOT in the registry (a `sync` was forgotten after /add-secret);
      stale   = a registry row whose secret was removed from secrets.yml.
    Reads plaintext key NAMES only — never decrypts a value, so it's CI-safe.
    """
    return sorted(present - registered), sorted(registered - present)


# A key SOPS only records: the app holds the credential and `sops set` alone rotates nothing.
# `sync` never touches an existing entry, so the field survives.
RECORD_SOURCE = "record"


def is_record(reg: Registry, name: str) -> bool:
    """Whether `name`'s registry entry carries `source: record`."""
    entry = reg.entries.get(name)
    return entry is not None and entry.source == RECORD_SOURCE


def record_names(reg: Registry) -> list[str]:
    """Every key marked `source: record`, sorted."""
    return sorted(n for n in reg.entries if is_record(reg, n))
