"""The seed plan over generated fleets of volumes, Backup CRs and targets.

The example tests in test_longhorn_seed.py hold one or two volumes. These draw fleets with
mixed group labels, in-flight and finished Backup CRs, recent and old seeds, and armed and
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
backups = st.lists(
    st.builds(
        ls.BackupCR,
        name=st.sampled_from(("seed-a", "seed-b", "weekly-1", "daily-2")),
        volumes=st.frozensets(st.sampled_from(NAMES), max_size=1),
        created_s=st.one_of(st.none(), st.floats(NOW_S - 3 * ls.DAY_S, NOW_S)),
        failed=st.booleans(),
    ),
    max_size=10,
)
armed = st.frozensets(st.sampled_from(TARGETS)).map(set)
unready = st.frozensets(st.sampled_from([f"seed-{i:04}" for i in range(8)])).map(set)


@st.composite
def seed_history(draw) -> list[ls.BackupCR]:
    """Seeds named within seconds of each other's creation, too old to reach the daily cap."""
    seconds = st.integers(0, 4).map(lambda s: NOW_S - 2 * ls.DAY_S + s)
    records = []
    for _ in range(draw(st.integers(1, 10))):
        name = draw(st.sampled_from(NAMES[:2]))
        stamp = datetime.fromtimestamp(draw(seconds), UTC)
        records.append(
            ls.BackupCR(
                name=ls.seed_name(name, draw(st.integers(0, 1)), stamp),
                volumes=frozenset({name}),
                created_s=draw(st.none() | seconds),
                failed=draw(st.sampled_from((True, True, True, False))),
            )
        )
    return records


def _backed_up(records: list[ls.BackupCR]) -> set[str]:
    return {name for r in records if not r.failed for name in r.volumes}


def _candidates(fleet: list[ls.Volume], records: list[ls.BackupCR]) -> list[ls.Volume]:
    backed_up = _backed_up(records)
    return [
        v
        for v in fleet
        if any(g.startswith("weekly-backup-d") for g in v.groups)
        and v.name not in backed_up
    ]


@given(volumes, backups, armed, unready)
def test_a_seed_is_always_a_lone_weekly_shard_with_no_backup_on_an_armed_target(
    fleet, records, targets, stuck
):
    # fact: k8s/roles/longhorn-seed/CLAUDE.md#What it writes, and how often (the autonomous-role contract)
    result = ls.plan(fleet, records, targets, stuck, JOBS, NOW_S)
    backed_up = _backed_up(records)
    by_name = {v.name: v for v in fleet}
    for chosen in result.seeds:
        seeded = by_name[chosen.volume]
        assert len(seeded.groups) == 1
        assert next(iter(seeded.groups)).startswith("weekly-backup-d")
        assert seeded.name not in backed_up
        assert chosen.target in targets
        assert chosen.name not in stuck


@given(volumes, backups, armed, unready)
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


@given(volumes, backups, armed, unready)
def test_every_unbacked_weekly_volume_is_seeded_or_held_with_a_reason(
    fleet, records, targets, stuck
):
    result = ls.plan(fleet, records, targets, stuck, JOBS, NOW_S)
    seen = [s.claim for s in result.seeds] + [
        c for claims in result.held.values() for c in claims
    ]
    assert sorted(seen) == sorted(v.claim for v in _candidates(fleet, records))


@given(st.sampled_from(NAMES[:2]), seed_history())
def test_a_seed_never_takes_the_name_of_an_existing_backup(name, records):
    fleet = [ls.Volume(name, f"homelab/{name}", frozenset({"weekly-backup-d3"}), "r2")]
    result = ls.plan(fleet, records, {"r2"}, set(), JOBS, NOW_S)
    assert bool(result.seeds) is (name not in _backed_up(records))
    assert not {s.name for s in result.seeds} & {r.name for r in records}
