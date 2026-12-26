"""Sends what Home Assistant logs as an error to the room's journal."""

import logging

from bedroom.room import Room


class LogTap(logging.Handler):
    """Copies Home Assistant's errors into the room's journal."""

    def __init__(self, room: Room):
        super().__init__(logging.ERROR)
        self.room = room

    def emit(self, record: logging.LogRecord) -> None:
        self.room.note("log", logger=record.name, message=record.getMessage())


def tap_log(room: Room) -> None:
    """Send every logged error to the room's journal, and nothing to the console."""
    _hand_errors_to(LogTap(room))


def untap_log() -> None:
    """Drop every logged error, so a house that has stopped prints nothing."""
    _hand_errors_to(logging.NullHandler())


def _hand_errors_to(handler: logging.Handler) -> None:
    logging.basicConfig(level=logging.ERROR, handlers=[handler], force=True)
