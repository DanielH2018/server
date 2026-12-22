#!/usr/bin/env python3
"""The off-site recovery kit's refresh date and the offline vault export's date: record, check.

The kit (`docs/recovery/break-glass.md`, item 8) is the only copy of the repo and the issue register
outside GitHub, and the operator refreshes it by hand. The offline vault export
(`docs/recovery/break-glass.md`, The offline vault export) is the only copy of the password vault
outside R2, and the operator exports it by hand. Nothing else in the tree can date either, so the
operator records each one in `secrets/recovery_kit.yml`:

  record — write the kit's refresh date (today, or --date) to the stamp. With --vault-export,
           write the vault export's date instead. Each keeps every other field in the stamp.
           Commit the file through a PR like any other change.
  check  — print each date's age and exit 0, or print every reason on one line and exit 1
           when a date is missing, unreadable, dated in the future, or older than its limit:
           MAX_AGE_DAYS for the kit, VAULT_EXPORT_MAX_AGE_DAYS for the export. The daily
           secret-rotation audit on daniel-box runs it and writes the verdict to its own
           `recovery-kit` check, which RecoveryKitStale reads.

No test or prek hook runs `check`: the stamp ages with the calendar, so a CI check would turn
every unrelated PR red on the day the kit crossed the limit.
"""

import argparse
import datetime as dt
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path


import yaml

from lib import yaml_fast
from lib.cli_help import ArgumentParser, error
from lib.exit_codes import RECOVERY_KIT_BAD_ARGS, RECOVERY_KIT_OK, RECOVERY_KIT_STALE
from lib.repo_paths import REPO

STAMP = REPO / "secrets" / "recovery_kit.yml"

# The kit also carries the repo bundle break-glass promotion renders from; a bundle predating `prod`
# cannot serve that runbook.
MAX_AGE_DAYS = 90

# homelab-secret-rotation-audit.timer runs `check` once a day.
AUDIT_PERIOD_DAYS = 1
VAULT_EXPORT_CADENCE_DAYS = 14
# The stamp holds a date, so an export made on its due day after that day's audit reaches the
# checkout (PR landing, then checkout-sync's 10-minute pull) only before the next audit.
VAULT_EXPORT_GRACE_DAYS = AUDIT_PERIOD_DAYS
VAULT_EXPORT_MAX_AGE_DAYS = VAULT_EXPORT_CADENCE_DAYS + VAULT_EXPORT_GRACE_DAYS

RECORD_COMMAND = "uv run python scripts/secrets_mgmt/recovery_kit.py record"

HEADER = (
    "# The off-site recovery kit's last refresh and the offline vault export's last date —\n"
    "# MANAGED by scripts/secrets_mgmt/recovery_kit.py. Run `recovery_kit.py record` after each\n"
    "# kit refresh, `recovery_kit.py record --vault-export` after each vault export, and commit\n"
    "# this file. The daily secret-rotation audit reads it (docs/recovery/longhorn-disaster-recovery.md,\n"
    "# The off-site recovery kit).\n"
)


@dataclass(frozen=True)
class Dated:
    """One date the stamp records: its YAML key, what it dates, and its age limit."""

    key: str
    subject: str
    max_age_days: int
    record_command: str


KIT = Dated(
    "refreshed", "the off-site recovery kit refresh", MAX_AGE_DAYS, RECORD_COMMAND
)
VAULT_EXPORT = Dated(
    "vault-export",
    "the offline vault export",
    VAULT_EXPORT_MAX_AGE_DAYS,
    f"{RECORD_COMMAND} --vault-export",
)
CHECKED = (KIT, VAULT_EXPORT)


class UnreadableStamp(Exception):
    """The stamp exists but holds no YAML mapping, so rewriting it would lose its fields."""


def _load(stamp: Path) -> dict:
    """The stamp's mapping, or an empty one when the file is missing or empty.

    Raises:
      UnreadableStamp: the file cannot be read, does not parse, or holds no mapping.
    """
    if not stamp.exists():
        return {}
    try:
        data = yaml_fast.safe_load(stamp.read_text())
    except (OSError, yaml.YAMLError) as e:
        raise UnreadableStamp(f"{stamp} does not parse as YAML: {e}") from e
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise UnreadableStamp(f"{stamp} holds a {type(data).__name__}, not a mapping")
    return data


def _as_date(value: object) -> dt.date | None:
    if isinstance(value, dt.date):
        return value
    try:
        return dt.date.fromisoformat(str(value))
    except ValueError:
        return None


def read_dates(stamp: Path) -> dict[Dated, dt.date | None]:
    """Each checked date the stamp records, None where it is missing or holds no date."""
    try:
        data = _load(stamp)
    except UnreadableStamp:
        data = {}
    return {dated: _as_date(data.get(dated.key)) for dated in CHECKED}


def stale_reason(dated: Dated, recorded: dt.date | None, today: dt.date) -> str | None:
    """Why `dated` needs doing again, or None when it is within its age limit."""
    if recorded is None:
        return (
            f"no date for {dated.subject} is recorded in secrets/recovery_kit.yml "
            f"(`{dated.key}:`); do it, run `{dated.record_command} --date YYYY-MM-DD` "
            "and commit the file"
        )
    if recorded > today:
        return (
            f"secrets/recovery_kit.yml dates {dated.subject} {recorded}, after today "
            f"({today}); record the real date with `{dated.record_command} --date YYYY-MM-DD`"
        )
    age = (today - recorded).days
    if age > dated.max_age_days:
        return (
            f"{dated.subject} was last done {recorded}, {age} days ago, past the "
            f"{dated.max_age_days}-day limit; do it again and run `{dated.record_command}`"
        )
    return None


def cmd_check(stamp: Path, today: dt.date) -> int:
    dates = read_dates(stamp)
    reasons = [
        reason
        for dated, recorded in dates.items()
        if (reason := stale_reason(dated, recorded, today)) is not None
    ]
    if reasons:
        print("; ".join(reasons))
        return RECOVERY_KIT_STALE
    print(
        "; ".join(
            f"{dated.subject} {recorded}, {(today - recorded).days} days ago"
            for dated, recorded in dates.items()
            if recorded is not None
        )
    )
    return RECOVERY_KIT_OK


def cmd_record(stamp: Path, dated: Dated, recorded: dt.date, today: dt.date) -> int:
    if recorded > today:
        error(f"{recorded} is after today ({today})")
        return RECOVERY_KIT_BAD_ARGS
    try:
        data = _load(stamp)
    except UnreadableStamp as e:
        error(
            f"{e}; fix the file by hand so no recorded date is lost, then record again"
        )
        return RECOVERY_KIT_BAD_ARGS
    data[dated.key] = recorded.isoformat()
    body = yaml.safe_dump(data, sort_keys=False, default_flow_style=False)
    stamp.write_text(HEADER + body)
    print(f"record: {dated.subject} on {recorded}; commit {stamp}")
    return RECOVERY_KIT_OK


def build_parser() -> ArgumentParser:
    p = ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = p.add_subparsers(dest="cmd", required=True)
    record = sub.add_parser(
        "record", help="record a recovery-kit refresh, or a vault export"
    )
    record.add_argument(
        "--date",
        type=dt.date.fromisoformat,
        help="the date, YYYY-MM-DD (default: today)",
    )
    record.add_argument(
        "--vault-export",
        action="store_true",
        help="record the offline vault export instead of a kit refresh",
    )
    sub.add_parser(
        "check",
        help=f"exit 1 when the kit is older than {MAX_AGE_DAYS} days or the vault "
        f"export older than {VAULT_EXPORT_MAX_AGE_DAYS} days",
    )
    return p


def main(
    argv: Sequence[str] | None = None, stamp: Path = STAMP, today: dt.date | None = None
) -> int:
    args = build_parser().parse_args(argv)
    today = today or dt.datetime.now(dt.UTC).date()
    if args.cmd == "record":
        dated = VAULT_EXPORT if args.vault_export else KIT
        return cmd_record(stamp, dated, args.date or today, today)
    return cmd_check(stamp, today)


if __name__ == "__main__":
    sys.exit(main())
