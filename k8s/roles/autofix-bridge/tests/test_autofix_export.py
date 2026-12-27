"""autofix-bridge exports each cycle's verdict (M6 batch B7).

`autofix.py` records the verdict to the shared `lib.check_exporter` exposition, the only place it
leaves the pod. A cycle that raises records 0. These tests
pass recorders through the seams `start_exporter`, `cycle_verdict` and `report_cycle` expose, so
no port is bound and no first-party module is patched.

Run: uv run pytest k8s/roles/autofix-bridge/tests/test_autofix_export.py
"""

from typing import Any, cast

import autofix


class _Recorder:
    """Stands in for the exposition, sharing one event list."""

    def __init__(self, events, deadlines=None):
        self.events = events
        self.deadlines = deadlines
        self.port = None

    def serve(self, port):
        self.port = port

    def record(self, tag, ok, now):
        self.events.append(("record", tag, ok))


def test_each_cycle_is_recorded_under_the_check_name():
    events = []
    recorder = cast(Any, _Recorder(events))
    autofix.report_cycle(recorder, True, "queue clean")
    autofix.report_cycle(recorder, False, "sonarr down")
    assert events == [
        ("record", "arr-autoblock", True),
        ("record", "arr-autoblock", False),
    ]


def test_the_exporter_covers_the_check_with_a_three_cycle_deadline():
    events = []
    made = []

    def factory(deadlines):
        made.append(_Recorder(events, deadlines))
        return made[0]

    exporter = autofix.start_exporter(9183, 300, factory=factory)
    assert exporter is made[0]
    assert made[0].port == 9183
    assert made[0].deadlines == {"arr-autoblock": 900}
