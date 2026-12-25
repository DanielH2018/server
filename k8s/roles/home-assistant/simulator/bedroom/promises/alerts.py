"""What the alerts promise."""

from collections.abc import Iterator
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from re import sub

import yaml

from bedroom.promises.book import (
    pushed,
    HOUR,
    MINUTE,
    Finding,
    alarm_ahead,
    away,
    believed,
    forgotten,
    later,
    rule,
    sensed,
)
from bedroom.room import AIR, CONTACT, NEXT_ALARM, source
from bedroom.trace import Span, Trace, overlap, without

FILES = Path(__file__).resolve().parents[3] / "files"


@dataclass(frozen=True)
class Limit:
    """One row of thresholds.yaml: a reading and the bound it should stay on the right side of."""

    name: str
    reading: str
    bound: float
    hysteresis: float
    is_upper: bool

    @property
    def id(self) -> str:
        """The threshold sensor's entity id, as Home Assistant makes it from the name."""
        slug = sub(r"[^a-z0-9]+", "_", self.name.lower()).strip("_")
        return f"binary_sensor.{slug}"

    def passed(self, value: str) -> bool:
        """Whether a reading is past the bound by more than the hysteresis."""
        return self._beyond(value) > self.hysteresis

    def cleared(self, value: str) -> bool:
        """Whether a reading is back inside the bound by more than the hysteresis."""
        return self._beyond(value) < -self.hysteresis

    def _beyond(self, value: str) -> float:
        if value in ("", "unknown", "unavailable"):
            return 0.0
        return (float(value) - self.bound) * (1 if self.is_upper else -1)


@cache
def _limits() -> tuple[Limit, ...]:
    rows = yaml.safe_load((FILES / "thresholds.yaml").read_text())
    return tuple(
        Limit(
            row["name"],
            row["entity_id"],
            row["upper"] if "upper" in row else row["lower"],
            row["hysteresis"],
            "upper" in row,
        )
        for row in rows
    )


HOLD = 5 * MINUTE  # the longest `delay_on` of a `_held` sensor in templates.yaml
SILENT = ("binary_sensor.bedroom_co2_high", "binary_sensor.bedroom_voc_high")


def _episodes(trace: Trace, limit: Limit) -> list[Span]:
    """Each stretch from the reading passing the limit until it is clear of it again."""
    steps = trace.reading(limit.reading)
    bad = steps.spans(limit.passed, trace.start)
    good = steps.spans(limit.cleared, trace.start)
    found: list[Span] = []
    for span in bad:
        if found and span.start < found[-1].end:
            continue
        end = min([g.start for g in good if g.start >= span.end], default=trace.end)
        found.append(Span(span.start, end))
    return found


def _source_out(trace: Trace, entity: str) -> list[Span]:
    names = [f"offline:{source(entity)}"]
    if source(entity) in ("fp300", "contact", "t1") or "0x" in entity:
        names.append("zigbee")
    return trace.fault(*names)


@rule("bedroom_threshold_alert's description; #12959")
def a_crossed_limit_always_alerts(trace: Trace) -> Iterator[Finding]:
    """A reading past its limit alerts once its hold is over, through restarts and dropouts."""
    for limit in _limits():
        if "overdue" in limit.reading:
            continue
        # docs/alerts-and-notifications.md: moderate CO2 and moderate VOC send no alert.
        if limit.id in SILENT:
            continue
        severe = next(
            (x for x in _limits() if x.id == limit.id.replace("_high", "_severe")),
            limit,
        )
        steps = trace.reading(limit.reading)
        for episode in _episodes(trace, limit):
            past = [
                s for s in steps.spans(limit.passed, trace.start) if s.start in episode
            ]
            seen = without(
                past,
                [*_source_out(trace, limit.reading), *later(trace.down(), MINUTE)],
            )
            seen = without(seen, trace.fault("offline:internet"))
            due = next(
                (
                    s.start + HOLD + 2 * MINUTE
                    for s in seen
                    if s.seconds > HOLD + 2 * MINUTE
                ),
                None,
            )
            if due is None:
                continue
            tags = {f"threshold_alert_{x.id}" for x in (limit, severe)}
            if not any(pushed(trace, tag, episode.start, due) for tag in tags):
                yield due, f"{limit.name}: {steps.at(episode.start)} raised no alert"


@rule(
    "docs/alerts-and-notifications.md: a restart while it stays bad does not alert again"
)
def an_alert_comes_once(trace: Trace) -> Iterator[Finding]:
    """One crossing of a limit sends one alert."""
    for limit in _limits():
        tag = f"threshold_alert_{limit.id}"
        for episode in _episodes(trace, limit):
            alerts = [
                at
                for at, d in trace.pushes()
                if at in episode
                and d.get("data", {}).get("tag") == tag
                and " is " in d["message"]
            ]
            # A repeat after an unclean shutdown is accepted: docs/alerts-and-notifications.md.
            unsaved = any(at in s for s in forgotten(trace) for at in alerts)
            if len(alerts) > 1 and not unsaved:
                yield alerts[1], f"{limit.name}: {len(alerts)} alerts for one crossing"


WATCHED = {
    "offline:airgradient": "sensor_offline_binary_sensor.bedroom_airgradient_offline",
    "offline:fp300": "sensor_offline_binary_sensor.bedroom_fp300_offline",
    "offline:fan": "sensor_offline_binary_sensor.tower_fan_offline",
    "zigbee": "zigbee_bridge",
}


@rule("bedroom_sensor_offline_alert and zigbee_bridge_offline")
def a_dead_device_is_reported(trace: Trace) -> Iterator[Finding]:
    """A watched device that is gone for eight minutes is reported, and so is its return."""
    for name, tag in WATCHED.items():
        for outage in trace.fault(name):
            down = later(trace.down(), MINUTE)
            deaf = trace.fault("offline:internet")
            seen = [s for s in without([outage], down) if s.seconds > 8 * MINUTE]
            if not seen or overlap([outage], deaf):
                continue
            end = min(seen[0].start + 8 * MINUTE, outage.end)
            if not pushed(trace, tag, outage.start, end):
                yield (
                    end,
                    f"{name} for {outage.seconds / MINUTE:.0f} min raised no alert",
                )
                continue
            back = Span(outage.end, outage.end + 3 * MINUTE)
            # "A device that recovers while HA is down sends no recovery; accepted" (alerts.yaml).
            again = [
                s
                for s in trace.fault(name, "zigbee")
                if s.start >= outage.start and s != outage
            ]
            if back.end > trace.end or overlap([back], [*down, *deaf, *again]):
                continue
            if not pushed(trace, tag, back.start, back.end):
                yield back.end, f"{name} ended and no recovery was sent"


@rule("bedroom_window_left_open's description; #12961")
def the_window_reminder_is_true(trace: Trace) -> Iterator[Finding]:
    """A window open for 15 minutes is mentioned once, and "shut" only follows a reminder."""
    open_ = trace.reading(CONTACT, "off").spans(lambda v: v == "on", trace.start)
    out = _source_out(trace, CONTACT)
    deaf = trace.fault("offline:internet")
    said = [
        (at, "open" in d["title"])
        for at, d in trace.pushes()
        if d.get("data", {}).get("tag") == "window_left_open"
    ]
    for span in open_:
        if any(span.start in s for s in trace.down()):
            continue  # Home Assistant never saw it shut, so it is the opening before.
        blind = [*out, *later(trace.down(), MINUTE), *deaf]
        clear = [s for s in without([span], blind) if s.seconds > 17 * MINUTE]
        reminders = [at for at, still in said if still and span.start < at < span.end]
        if clear and not [at for at in reminders if at <= clear[0].start + 17 * MINUTE]:
            yield (
                clear[0].start + 17 * MINUTE,
                "the window was left open and nothing said so",
            )
        if len(reminders) > 1:
            yield reminders[1], "a second reminder for one opening"
    for index, (at, still) in enumerate(said):
        if still and not any(at in s and at - s.start > 14 * MINUTE for s in open_):
            yield at, "a reminder for a window that is shut or was only just opened"
        again = index > 0 and any(said[index - 1][0] in s for s in forgotten(trace))
        if not still and not again and (index == 0 or not said[index - 1][1]):
            yield at, "the window was said to be shut again, after no reminder"


@rule("bedroom_window_advisor and bedroom_window_close_advisor; #12962")
def a_window_message_names_the_right_cause(trace: Trace) -> Iterator[Finding]:
    """A window message that names a pollutant names one that is past its limit."""
    for at, push in trace.pushes():
        tag = push.get("data", {}).get("tag")
        co2 = float(trace.reading(AIR + "carbon_dioxide", "0").at(at) or 0)
        pm = float(trace.reading("sensor.outdoor_pm2_5", "0").at(at) or 0)
        if tag == "window_advice" and "CO₂" in push["message"] and co2 <= 900:
            yield at, f"advised for stale air with CO2 at {co2:.0f} ppm"
        if tag == "window_close_advice" and "PM2.5" in push["message"] and pm <= 25:
            yield at, f"blamed PM2.5 at {pm:.0f}"


@rule("bedroom_bedtime_prompt's description; #12962")
def the_bedtime_prompt_comes(trace: Trace) -> Iterator[Finding]:
    """Someone up in the bedroom at wind-down time is asked about bedtime once that evening."""
    for eight in trace.at_clock(20):
        ahead = alarm_ahead(trace, eight)
        wind_down = (
            ahead - 9 * HOUR if ahead and 3 <= trace.clock(ahead).hour < 11 else None
        )
        # A late alarm's wind-down falls after midnight and is still tonight's.
        tonight = wind_down and wind_down < eight + 12 * HOUR
        due = wind_down if wind_down and tonight else eight
        around = Span(due - 2 * MINUTE, due + 2 * MINUTE)
        moved = any(
            around.start < at < around.end
            for at, _ in trace.entries("reading", entity=NEXT_ALARM)
        )
        if moved or not trace.start < due < trace.end - 3 * MINUTE:
            continue
        blocked = [
            *believed(trace, "input_boolean.bedroom_sleep_mode", "on"),
            *away(trace),
            *later(trace.down(), MINUTE),
            *trace.fault("offline:internet", "watch-frozen"),
        ]
        there = any(
            s.start < around.start and s.end > around.end for s in sensed(trace)
        )
        if not there or overlap([around], blocked):
            continue
        if not pushed(trace, "bedtime_prompt", trace.start, due + MINUTE):
            yield due, "nobody was asked about bedtime"


@rule("bedroom_notify's description")
def alerts_are_silent_during_sleep(trace: Trace) -> Iterator[Finding]:
    """While sleep mode is on, only an alert that may pierce makes a sound."""
    asleep = believed(trace, "input_boolean.bedroom_sleep_mode", "on")
    for at, push in trace.pushes():
        loud = push.get("data", {}).get("importance") == "default"
        if loud and any(s.start + 2 < at < s.end for s in asleep):
            yield at, f"a sounding push during sleep: {push['title']}"
