"""The seed plan over generated fleets of volumes, Backup CRs and targets.

The example tests in test_longhorn_seed.py hold one or two volumes. These draw fleets with
mixed group labels, in-flight, finished and failed Backup CRs of every age, and armed and
disarmed targets. The property tests run under the profile `tests/hypothesis_profiles.py`
loads.

Run: uv run pytest k8s/roles/longhorn-seed/tests/test_longhorn_seed_properties.py
"""

from datetime import UTC, datetime

import longhorn_seed as ls
from _seed_world import JOBS
from hypothesis import given
from hypothesis import strategies as st

NOW_S = datetime(2026, 12, 20, 12, 0, tzinfo=UTC).timestamp()
GROUPS = ("default", "no-backup", "weekly-backup-d3", "weekly-backup-d5")
TARGETS = ("default", "r2")
NAMES = tuple(f"pvc-{i:04}" for i in range(8))

volumes = st.lists(
    st.builds(
        ls.Volume,
        name=st.sampled_from(NAMES),
        claim=st.sampled_from(NAMES).map(lambda n: f"homelab/{n}"),
        groups=st.frozensets(st.sampled_from(GROUPS), max_size=2),
        target=st.sampled_from(TARGETS),
    ),
    max_size=8,
    unique_by=lambda v: v.name,
)
times = st.one_of(st.none(), st.floats(NOW_S - 10 * ls.DAY_S, NOW_S))
backups = st.lists(
    st.builds(
        ls.BackupCR,
        name=st.sampled_from(
            ("seed-a", "seed-b", "weekly-1", "daily-2", "seed-0000-20261220")
        ),
        volumes=st.frozensets(st.sampled_from(NAMES), max_size=1),
        target=st.sampled_from(TARGETS),
        created_s=times,
        taken_s=times,
        failed=st.booleans(),
    ),
    max_size=10,
)
armed = st.frozensets(st.sampled_from(TARGETS)).map(set)
stuck_sets = st.frozensets(st.sampled_from(NAMES)).map(set)


def _fresh(records: list[ls.BackupCR]) -> set[str]:
    return {
        name
        for r in records
        if not r.failed
        and (r.taken_s is None or NOW_S - r.taken_s <= ls.REPEAT_AFTER_S)
        for name in r.volumes
    }


def _due(fleet: list[ls.Volume], records: list[ls.BackupCR]) -> list[ls.Volume]:
    fresh = _fresh(records)
    return [
        v
        for v in fleet
        if any(g.startswith("weekly-backup-d") for g in v.groups)
        and v.name not in fresh
    ]


@given(volumes, backups, armed, stuck_sets)
def test_a_seed_is_always_a_due_lone_weekly_shard_on_a_usable_target(
    fleet, records, targets, stuck
):
    # fact: k8s/roles/longhorn-seed/CLAUDE.md#What it writes, and how often (the autonomous-role contract)
    result = ls.plan(fleet, records, targets, stuck, JOBS, NOW_S)
    failed_today = {
        r.target
        for r in records
        if r.failed
        and r.created_s is not None
        and r.created_s // ls.DAY_S == NOW_S // ls.DAY_S
    }
    by_name = {v.name: v for v in fleet}
    for chosen in result.seeds:
        seeded = by_name[chosen.volume]
        assert len(seeded.groups) == 1
        assert next(iter(seeded.groups)).startswith("weekly-backup-d")
        assert seeded.name not in _fresh(records)
        assert chosen.target in targets
        assert chosen.target not in failed_today
        assert seeded.name not in stuck
        assert chosen.name not in {r.name for r in records}


@given(volumes, backups, armed, stuck_sets)
def test_the_caps_bound_every_run(fleet, records, targets, stuck):
    # fact: k8s/roles/longhorn-seed/CLAUDE.md#What it writes, and how often (the autonomous-role contract)
    result = ls.plan(fleet, records, targets, stuck, JOBS, NOW_S)
    recent = sum(
        1
        for r in records
        if r.name.startswith("seed-")
        and r.created_s is not None
        and NOW_S - r.created_s < ls.DAY_S
    )
    assert len(result.seeds) <= ls.SEEDS_PER_RUN
    assert not result.seeds or recent + len(result.seeds) <= ls.SEEDS_PER_DAY


@given(volumes, backups, armed, stuck_sets)
def test_every_due_weekly_volume_is_seeded_or_held_with_a_reason(
    fleet, records, targets, stuck
):
    result = ls.plan(fleet, records, targets, stuck, JOBS, NOW_S)
    seen = [s.claim for s in result.seeds] + [
        c for claims in result.held.values() for c in claims
    ]
    assert sorted(seen) == sorted(v.claim for v in _due(fleet, records))
