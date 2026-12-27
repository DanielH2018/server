"""The poller routes no fall of a service the restart broker may restart.

Each test drives `main` through its seams, so it covers the config key as well as the rule.
"""

import json

import pytest
from _triage_poll_world import falls, poll_once, reads, write_config

ROUTES = '{"CrashLooping": "triage", "CrashLooping:docs": "triage"}'


def _queued_services(tmp_path, restart_services: str) -> set[str]:
    """The services whose crash loop queues an episode under `RESTART_SERVICES`."""
    restart = f"RESTART_SERVICES={restart_services}\n"
    config = write_config(tmp_path, routes=ROUTES, extra=restart)
    services = ("docs", "sonarr", "unmapped")
    looping = [fall for s in services for fall in falls("CrashLooping", service=s)]
    read = reads([], looping)
    assert poll_once(config, read, []) == 0  # the baseline
    assert poll_once(config, read, []) == 0
    inbox = tmp_path / "state" / "inbox"
    return {json.loads(p.read_text())["service"] for p in inbox.iterdir()}


def test_a_fall_of_a_restartable_service_opens_nothing_whatever_the_table_says(
    tmp_path,
) -> None:
    """An unmapped fall may be the restarted workload's, so it opens nothing either."""
    assert _queued_services(tmp_path / "listed", '["docs"]') == {"sonarr"}
    assert _queued_services(tmp_path / "empty", "[]") == {"docs", "sonarr", "unmapped"}


@pytest.mark.parametrize("extra", ["RESTART_SERVICES=docs\n", ""], ids=["bad", "gone"])
def test_a_poll_that_cannot_read_the_restartable_services_fails(
    tmp_path, extra
) -> None:
    """An empty set would route a listed service again, so the poll stops and pages."""
    with pytest.raises(ValueError, match="RESTART_SERVICES"):
        poll_once(write_config(tmp_path, routes=ROUTES, extra=extra), reads([]), [])
