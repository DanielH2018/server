"""Properties of `desired_labels` over any label set, any class and any disjoint tier lists."""

import longhorn_reconcile as lr
from hypothesis import example, given
from hypothesis import strategies as st

CLAIMS = ("ns/a", "ns/b", "ns/c", "ns/d")
COVERED = (lr.BACKUP_CLASS, lr.NO_BACKUP_CLASS)
# None is a claim the PVC list lacks, or no claim at all.
CLASSES = (None, "longhorn-static", *COVERED)
OTHER_KEYS = ("app", "longhorn.io/other")


@st.composite
def worlds(draw):
    placement = draw(
        st.fixed_dictionaries(
            {
                claim: st.one_of(
                    st.none(),
                    st.just("nobackup"),
                    st.just("r2"),
                    st.sampled_from(lr.SHARDS),
                )
                for claim in CLAIMS
            }
        )
    )
    tiers = {
        "r2": {c for c, p in placement.items() if p == "r2"},
        "weekly": {c: p for c, p in placement.items() if isinstance(p, int)},
        "nobackup": {c for c, p in placement.items() if p == "nobackup"},
    }
    keys = draw(st.sets(st.sampled_from(sorted(lr.label_keys()))))
    labels = dict.fromkeys(keys, lr.ENABLED)
    labels.update(draw(st.dictionaries(st.sampled_from(OTHER_KEYS), st.text())))
    return labels, draw(st.sampled_from(CLAIMS)), draw(st.sampled_from(CLASSES)), tiers


def _groups(labels):
    return {k for k in lr.group_keys() if labels.get(k) == lr.ENABLED}


def _in(*groups):
    return {lr.group_label(group): lr.ENABLED for group in groups}


def _placed(tiers, claim, **place):
    """`tiers` with `claim` taken off every list, then put where `place` says."""
    weekly = {c: s for c, s in tiers["weekly"].items() if c != claim}
    nobackup = tiers["nobackup"] - {claim}
    if "shard" in place:
        weekly[claim] = place["shard"]
    if place.get("nobackup"):
        nobackup = nobackup | {claim}
    return {"r2": tiers["r2"] - {claim}, "weekly": weekly, "nobackup": nobackup}


NO_LISTS: dict = {"r2": set(), "weekly": {}, "nobackup": set()}
WEEKLY_TIERS: dict = {"r2": set(), "weekly": {"ns/a": 2}, "nobackup": set()}
SHARD_3 = lr.weekly_shard_group(3)
# A volume on no list in two groups.
UNLISTED_IN_DEFAULT_AND_NO_BACKUP = (
    _in(lr.DEFAULT_GROUP, lr.NO_BACKUP_GROUP),
    "ns/d",
    lr.BACKUP_CLASS,
    NO_LISTS,
)
UNLISTED_IN_TWO_SHARDS = (
    _in(SHARD_3, lr.weekly_shard_group(5)),
    "ns/d",
    lr.BACKUP_CLASS,
    NO_LISTS,
)
STATIC_IN_DEFAULT_AND_NO_BACKUP = (
    _in(lr.DEFAULT_GROUP, lr.NO_BACKUP_GROUP),
    "ns/d",
    "longhorn-static",
    NO_LISTS,
)
# A listed claim whose volume holds no group label, in Longhorn's implicit `default`.
UNLABELLED_WEEKLY = ({}, "ns/a", lr.BACKUP_CLASS, WEEKLY_TIERS)
WEEKLY_IN_NO_BACKUP = (
    _in(lr.NO_BACKUP_GROUP),
    "ns/a",
    lr.BACKUP_CLASS,
    WEEKLY_TIERS,
)


@given(worlds())
@example(UNLISTED_IN_DEFAULT_AND_NO_BACKUP)
@example(UNLISTED_IN_TWO_SHARDS)
@example(STATIC_IN_DEFAULT_AND_NO_BACKUP)
def test_a_volume_ends_in_at_most_one_group(world):
    assert len(_groups(lr.desired_labels(*world))) <= 1


@given(worlds())
@example(UNLISTED_IN_TWO_SHARDS)
def test_a_second_pass_changes_nothing(world):
    labels, claim, storage_class, tiers = world
    once = lr.desired_labels(labels, claim, storage_class, tiers)
    assert lr.desired_labels(once, claim, storage_class, tiers) == once


@given(worlds(), st.sampled_from(COVERED))
@example(UNLABELLED_WEEKLY, lr.BACKUP_CLASS)
def test_a_no_backup_claim_ends_in_no_backup_alone(world, storage_class):
    labels, claim, _, tiers = world
    listed = storage_class == lr.BACKUP_CLASS
    tiers = _placed(tiers, claim, nobackup=listed)
    after = lr.desired_labels(labels, claim, storage_class, tiers)
    assert _groups(after) == set(_in(lr.NO_BACKUP_GROUP))


@given(worlds())
@example(UNLABELLED_WEEKLY)
@example(WEEKLY_IN_NO_BACKUP)
def test_a_weekly_claim_ends_in_its_shard_alone(world):
    labels, claim, _, tiers = world
    shard = tiers["weekly"].get(claim, 0)
    tiers = _placed(tiers, claim, shard=shard)
    after = lr.desired_labels(labels, claim, lr.BACKUP_CLASS, tiers)
    assert _groups(after) == set(_in(lr.weekly_shard_group(shard)))


@given(worlds())
@example(({**_in(SHARD_3)}, "ns/d", lr.BACKUP_CLASS, NO_LISTS))
def test_an_unlisted_claim_keeps_its_group(world):
    labels, claim, storage_class, tiers = world
    if len(_groups(labels)) != 1 or storage_class == lr.NO_BACKUP_CLASS:
        return
    after = lr.desired_labels(labels, claim, storage_class, _placed(tiers, claim))
    assert _groups(after) == _groups(labels)
