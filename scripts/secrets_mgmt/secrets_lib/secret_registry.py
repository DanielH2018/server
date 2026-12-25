"""Pure logic over the rotation registry: reconciliation, due dates and drift.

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


from secrets_mgmt.secrets_lib.secret_classify import classify
from secrets_mgmt.rotation_tools import DEFAULT_TIER_DAYS
from secrets_mgmt.secrets_lib.registry_model import Entry, Registry


def _stable_offset(name: str, span: int) -> int:
    """Deterministic 0..span-1 from the name — spreads due dates so they fan out."""
    return int(hashlib.sha256(name.encode()).hexdigest(), 16) % span


def stagger_span(days: int) -> int:
    """Days of pull-earlier stagger `due_date` applies to a `days`-cadence tier."""
    return max(14, days // 12)


def sync(
    reg: Registry,
    names: list[str],
    today: dt.date,
    tier_days: Mapping = DEFAULT_TIER_DAYS,
) -> tuple[list[str], list[str]]:
    """Reconcile the registry with the live secret names, in place.

    Adds each missing secret with its classified tier and `today` as its date, and deletes the
    row of each secret the store holds no longer.

    Returns:
      (added, dropped): `added` in the order of `names`, `dropped` sorted.
    """
    entries = reg.entries
    added = [name for name in names if name not in entries]
    for name in added:
        tier = classify(name)
        entries[name] = Entry(tier, today if tier_days[tier] else None)
    dropped = sorted(entries.keys() - set(names))
    for name in dropped:
        del entries[name]
    return added, dropped


def due_date(
    name: str, entry: Entry, tier_days: Mapping = DEFAULT_TIER_DAYS
) -> dt.date | None:
    """The date `name`'s secret comes due, or None when its tier has no cadence.

    The cadence carries a deterministic per-name stagger, and `name` is a required
    positional argument so that no caller can drop it and silently un-stagger the tier.
    `advance_last_rotated` moves every secret one commit changed to that commit's date, so a
    batch rotation would otherwise collapse a whole tier onto one due-date. Staggering here
    makes the spread a property of the cadence, so it is re-derived after every rotation
    however `last_rotated` was set.

    The stagger only ever SUBTRACTS. `days` is the cadence published in
    `docs/deploy/secret-rotation.md` and the `secret-tiers` fragment, so a secret must never come
    due later than `last_rotated + days`; pulling it earlier stays inside that promise.
    """
    days = tier_days.get(entry.tier)
    if not days or entry.last_rotated is None:
        return None
    # Changing the "due:" salt moves every due date.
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
    """The secrets the registry has no row for, and the rows that name no secret, each sorted."""
    return sorted(present - registered), sorted(registered - present)


# A key SOPS only records: the app holds the credential and `secret.py set` alone rotates nothing.
# `sync` never touches an existing entry, so the field survives.
RECORD_SOURCE = "record"


def is_record(reg: Registry, name: str) -> bool:
    """Whether `name`'s registry entry carries `source: record`."""
    entry = reg.entries.get(name)
    return entry is not None and entry.source == RECORD_SOURCE


def record_names(reg: Registry) -> list[str]:
    """Every key marked `source: record`, sorted."""
    return sorted(n for n in reg.entries if is_record(reg, n))
