"""`bedroom_notify` writes the note under HA's bell before anything can end the script.

A push that fails on its way to the phone only logs a line, so the note is the copy that remains.

Run: uv run pytest k8s/roles/home-assistant/tests/alerts/test_every_alert_leaves_a_note.py
"""

import json

import pytest
from home_sim import FILES, load_yaml, run_steps

ENDS_OR_SENDS = ('"stop"', '"event"', "notify.mobile_app_")


class Calls:
    """A house with nothing in it, which records the service calls."""

    def __init__(self):
        self.made = []

    def context(self) -> dict:
        return {}

    def call(self, service: str, data: dict) -> None:
        self.made.append((service, data))

    def delay(self, seconds: int) -> None:
        raise AssertionError("no step before the note waits")


def _steps_before_the_script_can_end() -> list[dict]:
    steps = load_yaml(FILES / "scripts/alerts.yaml")["bedroom_notify"]["sequence"]
    ends = [any(w in json.dumps(step) for w in ENDS_OR_SENDS) for step in steps]
    assert True in ends
    return [step for step in steps[: ends.index(True)] if "variables" not in step]


@pytest.mark.parametrize(
    ("fields", "call"),
    [
        (
            {},
            (
                "persistent_notification.create",
                {"notification_id": "t", "title": "Title", "message": "Body"},
            ),
        ),
        (
            {"recovery": True},
            ("persistent_notification.dismiss", {"notification_id": "t"}),
        ),
    ],
    ids=["an alert writes it", "a recovery dismisses it"],
)
def test_the_note_comes_before_a_hold_or_a_push(fields, call):
    house = Calls()
    scope = {"tag": "t", "title": "Title", "message": "Body", **fields}
    run_steps(_steps_before_the_script_can_end(), house, scope)
    assert house.made == [call]
