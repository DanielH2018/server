"""Properties of the cscli timestamp reader (`files/bouncer_prune.py:aware_time`).

Run: uv run pytest k8s/roles/crowdsec/tests/test_bouncer_prune_properties.py
"""

from datetime import UTC, datetime

import pytest
from hypothesis import given
from hypothesis import strategies as st

import bouncer_prune as bp

naive = st.datetimes(timezones=st.none())


@given(naive)
def test_a_stamp_with_no_offset_is_refused(when):
    with pytest.raises(ValueError, match="no UTC offset"):
        bp.aware_time(when.isoformat())


@given(st.dates())
def test_a_bare_date_is_refused(day):
    with pytest.raises(ValueError, match="no UTC offset"):
        bp.aware_time(day.isoformat())


@given(naive)
def test_a_stamp_with_an_offset_reads_as_that_instant(when):
    assert bp.aware_time(when.isoformat() + "Z") == when.replace(tzinfo=UTC)
    assert bp.aware_time(when.isoformat() + "+00:00") == when.replace(tzinfo=UTC)
    assert isinstance(bp.aware_time(when.isoformat() + "Z"), datetime)
