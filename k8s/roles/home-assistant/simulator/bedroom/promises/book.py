"""The register of promises, and the questions several of them ask of a day."""

from collections.abc import Callable, Iterable
from datetime import datetime
from functools import cache

from bedroom.room import NEXT_ALARM, PRESENCE, TRACKER
from bedroom.trace import Span, Trace, without

GUESSED = "a guess: nothing in the role states it"
MINUTE = 60
HOUR = 60 * MINUTE
LIT = 0.5  # percent; below this the room is dark

Finding = tuple[float, str]
Rule = Callable[[Trace], Iterable[Finding]]
RULES: dict[str, Rule] = {}
SOURCES: dict[str, str] = {}


def rule(source: str) -> Callable[[Rule], Rule]:
    """Register a promise and say where it is written down."""

    def register(judge: Rule) -> Rule:
        name = getattr(judge, "__name__", "")
        RULES[name], SOURCES[name] = judge, source
        return judge

    return register


LIGHT_BUTTONS = ("button_1", "button_2")


def later(spans: list[Span], seconds: float) -> list[Span]:
    """Each span, kept open that much longer: the time a device needs to recover."""
    return [Span(s.start, s.end + seconds) for s in spans]


def lamp_acts(trace: Trace) -> list[float]:
    """When the person did something by hand that may change the lights."""
    return [
        at
        for at, name, args in trace.acts()
        if name in ("voice", "scene", "tap")
        or (
            name == "dial"
            and (args[0].startswith(("dial_rotate", *LIGHT_BUTTONS, "button_4")))
        )
    ]


def alarms(trace: Trace) -> list[float]:
    """Each morning alarm that rang, 03:00 to 11:00 as `sensor.bedroom_wake_start` has it."""
    rang = [d["at"] for _, d in trace.entries("alarm")]
    return [at for at in rang if 3 <= trace.clock(at).hour < 11]


def first_alarms(trace: Trace) -> list[float]:
    """The alarms that start a wake. One that rings during another's ramp belongs to that wake."""
    found: list[float] = []
    for alarm in sorted(alarms(trace)):
        if not found or alarm - found[-1] >= 45 * MINUTE:
            found.append(alarm)
    return found


def alarm_ahead(trace: Trace, moment: float) -> float | None:
    """The watch's next alarm at `moment`, as an epoch time."""
    text = trace.reading(NEXT_ALARM, "unavailable").at(moment)
    return None if text == "unavailable" else _epoch(text)


@cache
def _epoch(text: str) -> float:
    return datetime.fromisoformat(text).timestamp()


def fallback_wakes(trace: Trace) -> list[float]:
    """Each weekday 05:00 whose morning has no alarm, when the fallback wake may start."""
    found = []
    for five in trace.at_clock(5):
        today = trace.clock(five).date()
        ahead = alarm_ahead(trace, five)
        coming = [ahead] if ahead and 3 <= trace.clock(ahead).hour < 11 else []
        rings_today = any(
            trace.clock(at).date() == today for at in [*alarms(trace), *coming]
        )
        if today.weekday() < 5 and not rings_today:
            found.append(five)
    return found


def wakes(trace: Trace) -> list[Span]:
    """Every wake window, 45 minutes from its start, on an alarm or the fallback."""
    starts = [a - 15 * MINUTE for a in alarms(trace)] + fallback_wakes(trace)
    return [Span(s, s + 45 * MINUTE + 5) for s in sorted(starts)]


def morning_resets(trace: Trace) -> list[float]:
    """Each moment that ends a night without a wake: 09:00, or a later alarm cancelled after that."""
    found = [at for at in trace.at_clock(9) if not _wake_due_or_running(trace, at)]
    for at, old, _ in trace.reading(NEXT_ALARM, "unavailable").changes():
        cancelled = old != "unavailable" and _wake_due(_epoch(old), trace, at)
        if (
            at >= trace.start
            and trace.clock(at).hour >= 9
            and cancelled
            and not _wake_due_or_running(trace, at)
        ):
            found.append(at)
    return sorted(found)


def _wake_due(alarm: float, trace: Trace, moment: float) -> bool:
    """Whether that alarm's wake starts within two hours of `moment`."""
    morning = 3 <= trace.clock(alarm).hour < 11
    return morning and 0 <= alarm - 15 * MINUTE - moment <= 2 * HOUR


def _wake_due_or_running(trace: Trace, moment: float) -> bool:
    ahead = alarm_ahead(trace, moment)
    if ahead and _wake_due(ahead, trace, moment):
        return True
    # Not `wakes`: an alarm inside another's ramp does not move the stamp the ramp runs from.
    starts = [a - 15 * MINUTE for a in first_alarms(trace)] + fallback_wakes(trace)
    return any(0 <= moment - start < 45 * MINUTE for start in starts)


def sensed(trace: Trace) -> list[Span]:
    """When the FP300 reported someone and could say so."""
    seen = trace.reading(PRESENCE, "off").spans(lambda v: v == "on", trace.start)
    return without(seen, trace.fault("offline:fp300", "zigbee"))


def away(trace: Trace) -> list[Span]:
    """When the phone placed the person outside the house."""
    return trace.reading(TRACKER, "home").spans(lambda v: v == "not_home", trace.start)


def started(trace: Trace) -> list[float]:
    """When Home Assistant came back up."""
    return [at for at, d in trace.entries("ha", state="started") if at >= trace.start]


def forgotten(trace: Trace) -> list[Span]:
    """The 15 minutes before each kill, whose changes Home Assistant may not have saved."""
    kills = [at for at, _ in trace.entries("ha", state="killed")]
    return [Span(at - 15 * MINUTE, at) for at in kills]


def believed(trace: Trace, entity: str, value: str) -> list[Span]:
    """When Home Assistant held an entity at a value, while running."""
    return without(
        trace.state(entity).spans(lambda v: v == value, trace.start), trace.down()
    )


def pushed(
    trace: Trace, tag: str, start: float, end: float, text: str = ""
) -> list[float]:
    """When a push with that tag reached the phone, or was held for the arrival digest."""
    pushed = [
        at
        for at, d in trace.pushes()
        if start <= at <= end
        and d.get("data", {}).get("tag") == tag
        and text in d["message"]
    ]
    held = [
        at
        for at, d in trace.entries("state", entity="sensor.bedroom_held_alerts")
        if start <= at <= end and tag in (d["attributes"].get("held") or {})
    ]
    return sorted(pushed + held)
