"""When the landing queue and *Changes* may say they are empty, over drawn failures and lags."""

import json
import shutil

import pytest
from hypothesis import example, given
from hypothesis import strategies as st
from test_deploy_ui_page_js import STAGES, _inflight, page_eval

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None, reason="node is not installed"
)

_NOTE = st.sampled_from(["", "land.sh exited 1"]) | st.text(min_size=1, max_size=20)


@given(unavailable=_NOTE, lagging=_NOTE)
@example(unavailable="land.sh exited 1", lagging="")
def test_only_a_complete_read_says_no_landings_are_in_flight(unavailable, lagging):
    body = _inflight([]) | {
        "landings_unavailable": unavailable,
        "landings_lagging": lagging,
        "turn": None,
        "stages": [],
    }
    said = page_eval(f"queue({json.dumps(body)}).includes('>no landings in flight<')")
    assert said is (not unavailable and not lagging)


@given(
    notes=st.fixed_dictionaries(
        {},
        optional={
            f"{source}_{state}": _NOTE
            for source, state in (
                ("prs", "unavailable"),
                ("landings", "unavailable"),
                ("landings", "lagging"),
                ("batches", "unavailable"),
                ("batches", "lagging"),
            )
        },
    )
)
@example(notes={"prs_unavailable": "gh: rate limited"})
def test_only_complete_sources_say_no_changes_are_open(notes):
    body = {"changes": [], "stages": STAGES} | notes
    said = page_eval(f"changes({json.dumps(body)}).includes('>no open changes<')")
    assert said is not any(notes.values())
