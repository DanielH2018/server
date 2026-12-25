"""`secret_registry.sync` over generated registries and live name sets.

The oracle is set arithmetic over the drawn inputs: afterwards the registry has one row per
live secret, and a row that was there survives untouched. The property test runs under the
profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/secrets_mgmt/tests/test_secret_sync_properties.py
"""

import datetime as dt

from hypothesis import given
from hypothesis import strategies as st

from secrets_mgmt.secrets_lib.registry_model import Entry, Registry
from secrets_mgmt.secrets_lib.secret_registry import sync

TODAY = dt.date(2026, 12, 12)
NAMES = st.sampled_from(
    ["a_push_token", "b_password", "c_api_key", "d_webhook", "e_secret", "f_token"]
)
NAME_SETS = st.frozensets(NAMES)


@given(registered=NAME_SETS, live=NAME_SETS)
def test_sync_leaves_exactly_one_row_per_live_secret(registered, live):
    before = {name: Entry("assisted", dt.date(2026, 1, 1)) for name in registered}
    reg = Registry(entries=dict(before))
    added, dropped = sync(reg, sorted(live), TODAY)
    assert added == sorted(live - registered)
    assert dropped == sorted(registered - live)
    assert reg.entries.keys() == live
    for name in registered & live:
        assert reg.entries[name] is before[name]
