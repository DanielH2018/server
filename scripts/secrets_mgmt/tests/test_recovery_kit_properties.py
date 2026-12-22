"""`recovery_kit` record and verdict over generated stamps and dates.

The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/secrets_mgmt/tests/test_recovery_kit_properties.py
"""

import datetime as dt

import yaml
from hypothesis import given
from hypothesis import strategies as st

from lib import yaml_fast
from secrets_mgmt.recovery_kit import CHECKED, main, stale_reason

TODAY = dt.date(2026, 11, 14)
OWNED = {dated.key for dated in CHECKED}

other_fields = st.dictionaries(
    st.text("abcdefghijklmnopqrstuvwxyz_-", min_size=1, max_size=12).filter(
        lambda key: key not in OWNED
    ),
    st.one_of(st.text(max_size=20), st.integers(), st.booleans()),
    max_size=5,
)


@given(
    fields=other_fields,
    vault_export=st.booleans(),
    recorded=st.dates(max_value=TODAY),
)
def test_record_keeps_every_field_it_does_not_own(
    tmp_path_factory, fields, vault_export, recorded
):
    stamp = tmp_path_factory.mktemp("stamp") / "recovery_kit.yml"
    stamp.write_text(yaml.safe_dump(fields))
    argv = ["record", "--date", recorded.isoformat()]
    if vault_export:
        argv.append("--vault-export")

    main(argv, stamp=stamp, today=TODAY)

    owned = "vault-export" if vault_export else "refreshed"
    assert yaml_fast.safe_load(stamp.read_text()) == {
        **fields,
        owned: recorded.isoformat(),
    }


@given(dated=st.sampled_from(CHECKED), age=st.integers(min_value=0, max_value=400))
def test_a_date_is_stale_exactly_when_its_age_passes_its_limit(dated, age):
    recorded = TODAY - dt.timedelta(days=age)

    stale = stale_reason(dated, recorded, TODAY) is not None

    assert stale == (age > dated.max_age_days)
