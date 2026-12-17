"""`secret_registry.sync` over generated registries, live name sets and retired sets.

The oracle is set arithmetic over the drawn inputs: a departed row is deleted exactly when its
name is retired, and every other row survives untouched. The property tests run under the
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


@given(registered=NAME_SETS, live=NAME_SETS, retired=NAME_SETS)
def test_sync_deletes_exactly_the_departed_retired_rows(registered, live, retired):
    before = {name: Entry("assisted", dt.date(2026, 1, 1)) for name in registered}
    reg = Registry(entries=dict(before))
    added, dropped, stale = sync(reg, sorted(live), TODAY, retired=retired)
    departed = registered - live
    assert dropped == sorted(departed & retired)
    assert stale == sorted(departed - retired)
    assert sorted(added) == sorted(live - registered)
    assert set(reg.entries) == live | (departed - retired)
    for name in registered & set(reg.entries):
        assert reg.entries[name] is before[name]
