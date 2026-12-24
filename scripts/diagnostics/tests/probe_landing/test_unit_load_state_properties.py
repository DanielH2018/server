"""`probe.py unit` and `probe.py lander` over generated `systemctl show` answers.

systemd answers `LoadState` for every unit name, so an answer without one is a failed read. An
answer that names a state other than `loaded` is the fail verdict.
"""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from diagnostics.probe_lib import host_unit, lander
from lib import observability
from lib.exit_codes import PROBE_FAILED

BASE = "homelab-builder"

_props = st.dictionaries(
    st.sampled_from(["ActiveState", "SubState", "Result", "ExecMainStatus"]),
    st.sampled_from(["", "active", "failed", "success", "0"]),
)


def _unit(show):
    doc = {
        "host": "daniel-box",
        "show": {f"{BASE}.service": show, f"{BASE}.timer": {"LoadState": "loaded"}},
    }
    return host_unit.report(doc, BASE, now=0.0, last=10)


def _lander(show):
    doc = {
        "host": "daniel-box",
        "journal": {"lander": {"rc": 0, "stderr": "", "entries": []}},
        "show": {lander.UNIT: show},
    }
    return lander.report(doc, now=0.0, period=600, ceiling=1800)


@pytest.mark.parametrize("report", [_unit, _lander])
@given(props=_props, blank=st.booleans())
def test_an_answer_without_a_load_state_is_unreadable(report, props, blank):
    with pytest.raises(observability.Unreadable):
        report(props | ({"LoadState": ""} if blank else {}))


@pytest.mark.parametrize("report", [_unit, _lander])
@given(props=_props, load=st.sampled_from(["not-found", "masked", "bad-setting"]))
def test_a_unit_systemd_did_not_load_is_the_fail_verdict(report, props, load):
    _, code = report(props | {"LoadState": load})
    assert code == PROBE_FAILED
