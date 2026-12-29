"""Filters and builder helpers naming the Longhorn backup groups from `longhorn_backups`.

`scripts/lib/longhorn_lib/longhorn_backups.py` names the backup groups once for every Python
reader. A one-byte difference renames a live group: its volumes drop out of their
RecurringJob and nothing fails, so a renderer takes each name from here.

- `weekly_backup_group`: the group of weekly shard N, `weekly-backup-d<N>`, for the
  `longhorn-backup` builder.
- `longhorn_r2_claims`, `longhorn_weekly_claims` and `longhorn_nobackup_claims`: the R2,
  weekly and no-backup volume sets, derived from each `containers_list` entry.
- `longhorn_backup_name`: a bare name by key — the label prefix, a group or a BackupTarget —
  for a template that matches on a name rather than writing one label, such as the restore
  drill's jq selector.

Each raises `ValueError` on a shard or a key the module does not define, so a typo fails the
render instead of writing a label no RecurringJob selects. `lib.guard_jinja_env` registers
the ones a template calls, so the `ValueError` reaches the operator as
`FilterError("<filter>: ...")`.
"""

from collections.abc import Mapping, Sequence
from typing import Any

from lib.longhorn_lib import longhorn_backups
from renderer.template_filters.service_tier import HOME_CRITICAL, tier_entries

# The tier group whose `backup_claims` the daily R2 tier holds: home-edge and home-automation.
R2_TIER = HOME_CRITICAL


_SHARDS = range(longhorn_backups.WEEKLY_SHARDS)


def weekly_backup_group(shard: int) -> str:
    """The group name of weekly shard `shard`, refusing a shard outside 0 to 6."""
    if int(shard) not in _SHARDS:
        raise ValueError(f"shard {shard!r} is outside 0-{len(_SHARDS) - 1}")
    return longhorn_backups.weekly_shard_group(int(shard))


def longhorn_r2_claims(
    containers_list: Sequence[Mapping[str, Any]] | None, namespace: str
) -> list[str]:
    """`namespace/claim` for every volume backed up daily to R2, in list order.

    That is each `backup_claims` volume of an `R2_TIER` entry, then each entry's
    `r2_backup_claims`: a volume outside that tier whose loss is not recoverable from its
    sources within a week. `namespace` is the default for an entry that names none; pass
    `k8s_namespace`. Raises `ValueError` on a claim declared twice.
    """
    found = [
        f"{entry.get('namespace') or namespace}/{claim}"
        for entry in tier_entries(containers_list, R2_TIER)
        for claim in entry.get("backup_claims") or []
    ]
    for entry in containers_list or []:
        for claim in entry.get("r2_backup_claims") or []:
            pvc = f"{entry.get('namespace') or namespace}/{claim}"
            if pvc in found:
                raise ValueError(f"{pvc} is declared twice")
            found.append(pvc)
    return found


def longhorn_weekly_claims(
    containers_list: Sequence[Mapping[str, Any]] | None, namespace: str
) -> dict[str, int]:
    """`{namespace/claim: shard}` for every entry's `weekly_backup_claims`, in list order.

    DECIDED: the shard is declared per claim, never derived from a position. It was the
    claim's index mod 7 in a hand list, so one deletion moved every volume below it to another
    weekday and could stack two heavy volumes on one B2 cap-day.

    `namespace` is the default for an entry that names none; pass `k8s_namespace`. Raises
    `ValueError` on a shard outside 0 to 6 or a claim two entries declare.
    """
    found: dict[str, int] = {}
    for entry in containers_list or []:
        for claim, shard in (entry.get("weekly_backup_claims") or {}).items():
            pvc = f"{entry.get('namespace') or namespace}/{claim}"
            # YAML's `true` is a bool and a bool is an int; not `type(shard) is int`, since Ansible
            # passes its own tagged int subclass.
            if (
                isinstance(shard, bool)
                or not isinstance(shard, int)
                or shard not in _SHARDS
            ):
                raise ValueError(
                    f"{pvc} declares shard {shard!r}, "
                    f"not an integer 0-{len(_SHARDS) - 1}"
                )
            if pvc in found:
                raise ValueError(f"{pvc} is declared twice")
            found[pvc] = int(shard)
    return found


def longhorn_nobackup_claims(
    containers_list: Sequence[Mapping[str, Any]] | None, namespace: str
) -> list[str]:
    """`namespace/claim` for every entry's `no_backup_claims`, in list order.

    `namespace` is the default for an entry that names none; pass `k8s_namespace`.
    """
    return [
        f"{entry.get('namespace') or namespace}/{claim}"
        for entry in containers_list or []
        for claim in entry.get("no_backup_claims") or []
    ]


# The bare names `longhorn_backup_name` returns, by key.
NAMES = {
    "label_prefix": longhorn_backups.GROUP_LABEL_PREFIX,
    "default_group": longhorn_backups.DEFAULT_GROUP,
    "no_backup_group": longhorn_backups.NO_BACKUP_GROUP,
    "b2_target": longhorn_backups.B2_TARGET,
    "r2_target": longhorn_backups.R2_TARGET,
}


def longhorn_backup_name(key: str) -> str:
    """The name `key` stands for in `NAMES`, refusing a key it does not list."""
    if key not in NAMES:
        raise ValueError(
            f"{key!r} is not a Longhorn backup name; known: {', '.join(sorted(NAMES))}"
        )
    return NAMES[key]
