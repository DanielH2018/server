from enum import StrEnum

from lib.wait_reading import Reading


class _State(StrEnum):
    READY = "ready"
    NO_HOST = "no-host"


def test_a_reading_prints_as_the_state_and_detail_object_cc_wait_reads():
    assert (
        Reading(_State.NO_HOST, "no host read").to_json()
        == '{"state": "no-host", "detail": "no host read"}'
    )
