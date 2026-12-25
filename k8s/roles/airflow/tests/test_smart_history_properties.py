"""Properties of the reading `smart_history.smart_rows` files under a day."""

from datetime import date

from hypothesis import given
from hypothesis import strategies as st

from dags.homelab_warehouse import smart_history as sh
from dags.homelab_warehouse.prom_rollup import EXPECTED_HOSTS, DayWindow

WINDOW = DayWindow.for_day(date(2026, 12, 25))
# Steps from a day before the window to a day after it.
STEPS = st.integers(-288, 576)


def series(host: str, steps: set[int]) -> dict:
    """One drive's series, each sample's value being its own step."""
    return {
        "metric": {
            "instance": host,
            "serial_number": host.upper(),
            "model_name": "m",
            "attribute": "power_on_hours",
        },
        "values": [[WINDOW.start + n * sh.STEP_S, str(n)] for n in steps],
    }


@given(st.sets(STEPS), st.integers(0, 287))
def test_a_day_files_its_first_reading_and_none_from_another_day(steps, inside):
    steps = steps | {inside}
    rows = sh.smart_rows(WINDOW, [series(host, steps) for host in EXPECTED_HOSTS])

    first = min(n for n in steps if 0 <= n < 288)
    assert [(row[0], row[4]) for row in rows] == [(WINDOW.day, first)] * 2
