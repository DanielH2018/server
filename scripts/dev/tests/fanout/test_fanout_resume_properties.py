"""Properties of the time `place resume` reads from a landing's log.

Run: uv run pytest scripts/dev/tests/fanout/test_fanout_resume_properties.py
"""

import contextlib
import io
from datetime import UTC, datetime

from hypothesis import given
from hypothesis import strategies as st

from deploy_tools.land_lib.outcome import say
from dev.fanout_lib.resume import LandingLog

# Epoch seconds from 2020 to 2099.
TIMES = st.integers(1_577_836_800, 4_102_444_799).map(
    lambda at: datetime.fromtimestamp(at, UTC)
)
UNDATED_NAMES = st.from_regex(r"[a-z]{1,8}[0-9]{0,8}\.log", fullmatch=True)


@given(at=TIMES, name=UNDATED_NAMES)
def test_a_time_the_landing_printed_reads_as_the_same_time_in_a_logs_name(at, name):
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed):
        say("took the landing turn after 0s", at=at.timestamp())
    from_text = LandingLog(name, f"== arm\n{printed.getvalue()}VERDICT: x\n").stamp
    assert from_text == LandingLog(f"land1-{at:%Y%m%d-%H%M%S}.log", "").stamp
    assert from_text == f"{at:%Y%m%d-%H%M%S}"
