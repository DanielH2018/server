"""`longhorn.format_longhorn_summary`'s verdict over generated volume sets and target maps.

The oracle reads the drawn records: a run fails when the listing is empty, or when a volume
with no blocks has no target, a blank one, or the B2 target. The property tests run under the
profile `tests/hypothesis_profiles.py` loads.
"""

from hypothesis import given
from hypothesis import strategies as st

from diagnostics.probe_lib import longhorn
from lib.longhorn_lib import longhorn_backups

VOLUMES = ("pvc-a", "pvc-b", "pvc-c", "pvc-d")
TARGETS = (longhorn_backups.B2_TARGET, "", "r2", "nas")

_volume = st.fixed_dictionaries(
    {
        "blocks": st.integers(min_value=0, max_value=3),
        "block_bytes": st.integers(min_value=0, max_value=10**7),
        "cfgs": st.integers(min_value=0, max_value=3),
    }
)
_vols = st.dictionaries(st.sampled_from(VOLUMES), _volume)
_targets = st.dictionaries(st.sampled_from(VOLUMES), st.sampled_from(TARGETS))


def _restorable_or_elsewhere(v: dict[str, int], target: str | None) -> bool:
    return v["blocks"] > 0 or target not in (None, "", longhorn_backups.B2_TARGET)


@given(vols=_vols, targets=_targets)
def test_the_exit_code_fails_only_on_an_empty_listing_or_an_empty_b2_volume(
    vols, targets
):
    _, code = longhorn.format_longhorn_summary(vols, targets)
    healthy = bool(vols) and all(
        _restorable_or_elsewhere(v, targets.get(name)) for name, v in vols.items()
    )
    assert code == (0 if healthy else 1)


@given(vols=_vols, targets=_targets)
def test_an_off_b2_volume_is_never_named_as_missing_data(vols, targets):
    text, _ = longhorn.format_longhorn_summary(vols, targets)
    missing = text.partition("NO DATA BLOCKS for: ")[2].partition(" —")[0].split(", ")
    for name, v in vols.items():
        if v["blocks"] == 0:
            elsewhere = _restorable_or_elsewhere(v, targets.get(name))
            assert (name in missing) is not elsewhere
