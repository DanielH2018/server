"""Which report `soak_stores.stored_after` takes as the last one before R's artifact was stored.

kube-state-metrics reports `homelab`'s artifact revision each scrape. The drawn reports end in a
run of R's artifact, revisit revisions the way a reset re-promotes an older digest, and lose any
prefix to the range. The property tests run under the profile `tests/hypothesis_profiles.py`
loads.
"""

from hypothesis import given
from hypothesis import strategies as st

import soak_stores
from _soak_world import ARTIFACT, SCRAPE, T0

_OTHER_ARTIFACT = "prod@sha256:" + "1" * 64
_THIRD_ARTIFACT = "prod@sha256:" + "2" * 64


@st.composite
def _reports(draw) -> tuple[list, float | None]:
    """`soak_stores.stores` over a range ending in a run of ARTIFACT, and the report that precedes the run.

    The runs revisit revisions, as a reset to `last-good` re-promotes an older digest, a
    report with no artifact lands anywhere, an outage may delay the last run's first report,
    and the range may cut any prefix.
    """
    drawn = draw(
        st.lists(
            st.sampled_from([ARTIFACT, _OTHER_ARTIFACT, _THIRD_ARTIFACT]), max_size=5
        )
    ) + [ARTIFACT]
    runs = [r for i, r in enumerate(drawn) if i == 0 or r != drawn[i - 1]]
    outage = draw(st.integers(min_value=0, max_value=3 * SCRAPE))
    reports = []
    for i, revision in enumerate(runs):
        late = outage if i == len(runs) - 1 else 0
        for _ in range(draw(st.integers(min_value=1, max_value=4))):
            reports.append((T0 + SCRAPE * len(reports) + late, revision))
    kept = reports[draw(st.integers(min_value=0, max_value=len(reports) - 1)) :]
    previous = [at for at, named in kept if named != ARTIFACT]
    series: dict[str, list] = {}
    for at, named in kept:
        series.setdefault(named, []).append([at, "1"])
    result = [{"metric": {"revision": r}, "values": v} for r, v in series.items()]
    holes = draw(st.lists(st.integers(min_value=0, max_value=len(reports)), max_size=2))
    if holes:
        result.append(
            {
                "metric": {"ready": "Unknown"},
                "values": [[T0 + SCRAPE * h - 1, "1"] for h in holes],
            }
        )
    return result, previous[-1] if previous and outage <= SCRAPE else None


@given(_reports())
def test_stored_after_is_the_report_before_the_last_run_or_none_once_cut_or_late(
    drawn,
):
    result, expected = drawn
    assert soak_stores.stored_after(result, ARTIFACT, 2 * SCRAPE) == expected
