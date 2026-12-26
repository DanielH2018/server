#!/usr/bin/env python3
"""The snapshot reaper against a recurring-job group that has no RecurringJob by design.

The `no-backup` group is an opt-out: the `longhorn` builder's `nobackup_class`
selects it so Longhorn's default-group job stops claiming the volume, and no RecurringJob ever
claims it. `snapshot_owner_map` must not resolve it to `""` — the same value a renamed
RecurringJob leaves — or the unresolved-owner ABORT refuses every run on a cluster where
volumes carry that label.

The pair here is the opt-out floor: a run with opt-out volumes proceeds, and a genuinely missing
RecurringJob beside one still refuses. `tests/longhorn/test_longhorn_reap_opt_out_groups.py`
pins the group list itself to the StorageClasses that assign it.

The last pair holds the native trim's per-job label (target slice H2.2a) as no tier: an opt-out
volume that carries it keeps its sentinel, and the group form, its red half, loses it.

Run: uv run pytest scripts/backup/tests/test_longhorn_reap_opt_out_snapshots.py
"""

TRIM_JOB_LABEL = "recurring-job.longhorn.io/trim"
