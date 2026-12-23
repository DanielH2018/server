"""What the fan, the purifier, the display and an empty house promise."""

from collections.abc import Iterator

from bedroom.promises.book import (
    LIT,
    pushed,
    GUESSED,
    MINUTE,
    Finding,
    alarms,
    away,
    believed,
    later,
    morning_resets,
    rule,
    sensed,
    started,
)
from bedroom.room import DISPLAY
from bedroom.trace import Span, Trace, overlap, without


@rule("bedroom_away's description")
def leaving_home_turns_things_off(trace: Trace) -> Iterator[Finding]:
    """The lights and the fan are off 35 minutes after the person leaves the house."""
    restarts = [s.start for s in trace.down()]
    for span in away(trace):
        # "Known gap: a restart while away misses the transition" (presence.yaml).
        if any(span.start - MINUTE < at < span.start + 31 * MINUTE for at in restarts):
            continue
        late = Span(span.start + 35 * MINUTE, span.end)
        if late.seconds <= 0:
            continue
        excused = trace.fault("lost-", "offline:light", "offline:fan", "zigbee")
        if overlap([Span(span.start, late.start)], excused):
            continue
        if trace.level().at(late.start) > LIT:
            yield (
                late.start,
                f"the lights are at {trace.level().at(late.start)}% with nobody home",
            )
        if trace.fan().at(late.start):
            yield (
                late.start,
                f"the fan is at level {trace.fan().at(late.start)} with nobody home",
            )


@rule("bedroom_unexpected_occupancy's description")
def someone_in_an_empty_house_raises_an_alarm(trace: Trace) -> Iterator[Finding]:
    """Presence in the bedroom while the person is away sends an alert within two minutes."""
    edges = [s for s in sensed(trace) if s.start > trace.start and s.seconds > 40]
    quiet = [*later(trace.down(), 6 * MINUTE), *trace.fault("offline:internet")]
    for span in edges:
        inside = [
            a
            for a in away(trace)
            if a.start + 6 * MINUTE < span.start < a.end - 2 * MINUTE
        ]
        if not inside or overlap([Span(span.start, span.start + 2 * MINUTE)], quiet):
            continue
        if not pushed(
            trace, "unexpected_occupancy", span.start, span.start + 2 * MINUTE
        ):
            yield span.start, "presence in the empty house raised no alarm"


@rule("bedroom_fan_manual_detect's description; #12962")
def only_a_hand_sets_the_fan_override(trace: Trace) -> Iterator[Finding]:
    """The fan's manual override turns on only when the person changes the fan."""
    acts = [
        at
        for at, name, args in trace.acts()
        if name in ("fan_remote", "fan_app", "tap", "dial")
    ]
    boots = started(trace)
    for at, old, new in trace.state("input_boolean.bedroom_fan_manual").changes():
        by_hand = any(0 <= at - t < MINUTE for t in acts)
        # bedroom_fan_startup_reconcile rebuilds the override after a start.
        rebuilt = any(0 <= at - t < 6 * MINUTE for t in boots)
        if (
            at >= trace.start
            and (old, new) == ("off", "on")
            and not by_hand
            and not rebuilt
        ):
            yield at, "the fan override turned on, and nobody had touched the fan"


@rule("docs/climate-and-air.md; bedroom_fan_startup_reconcile's description")
def a_hand_set_fan_is_kept(trace: Trace) -> Iterator[Finding]:
    """A fan speed set by hand stays until the person, the morning or leaving home resets it."""
    acts = [
        (at, name, args)
        for at, name, args in trace.acts()
        if name in ("fan_remote", "fan_app", "dial")
    ]
    for index, (act, name, args) in enumerate(acts):
        if name == "dial" and not str(args[0]).startswith(
            ("dial_rotate", "button_3_hold")
        ):
            continue
        settled = act + 15
        level = trace.fan().at(settled)
        if level == trace.fan().at(act - 0.01):
            continue  # The dial was on the lights, or the fan was at that level.
        if any(act in span for span in away(trace)):
            continue  # Started from outside, so the away shut-off is still to come.
        ends = [
            trace.end,
            *(at for at, _, _ in acts[index + 1 :]),
            *(a.start for a in away(trace)),
        ]
        ends += [*trace.at_clock(5), *morning_resets(trace)]
        ends += [a - 15 * MINUTE for a in alarms(trace)]
        ends += [s.start for s in trace.fault("offline:fan")]
        end = min(t for t in ends if t > act)
        # A kill can bring back an override up to 15 minutes old, and the reconcile rebuilds only a
        # speed more than one level from the automatic one.
        end = min(
            [end, *(t for t, _ in trace.entries("ha", state="killed") if t > act)]
        )
        for at, _, new in trace.fan().changes():
            if settled < at < end and new != level:
                yield (
                    at,
                    f"{name} {args[0]} left the fan at {level}, and it went to {new} by itself",
                )
                break


@rule("docs/lighting-and-presence.md: the floor guarantees white noise")
def the_fan_hums_through_the_night(trace: Trace) -> Iterator[Finding]:
    """In sleep mode the fan runs at level 2 to 5, unless the person set it."""
    wrong = trace.fan().spans(lambda level: not 2 <= level <= 5, trace.start)
    asleep = believed(trace, "input_boolean.bedroom_sleep_mode", "on")
    excused = [
        *believed(trace, "input_boolean.bedroom_fan_manual", "on"),
        *away(trace),
        *later(trace.down(), 5 * MINUTE),
        *later(trace.fault("offline:fan"), 5 * MINUTE),
    ]
    for span in without(overlap(wrong, asleep), excused):
        if span.seconds > 15 * MINUTE:
            yield (
                span.start,
                f"the fan is at level {trace.fan().at(span.start)} in sleep mode",
            )


@rule("bedroom_air_purifier_presence's description")
def the_purifier_follows_the_person(trace: Trace) -> Iterator[Finding]:
    """The purifier stops within 15 minutes of an empty room with clean air."""
    running = trace.plug().spans(bool, trace.start)
    nobody = without([Span(trace.start, trace.end)], later(sensed(trace), 0))
    empty = overlap(running, nobody)
    excused = [
        *believed(trace, "binary_sensor.bedroom_purifier_hold", "on"),
        *believed(trace, "binary_sensor.bedroom_pm2_5_high_held", "on"),
        *believed(trace, "binary_sensor.bedroom_voc_high_held", "on"),
        *later(trace.down(), 8 * MINUTE),
        *later(trace.fault("offline:fp300", "zigbee"), 8 * MINUTE),
    ]
    for span in without(empty, excused):
        if span.seconds > 15 * MINUTE:
            yield (
                span.start,
                f"the purifier ran {span.seconds / MINUTE:.0f} min for nobody",
            )


@rule("bedroom_display_dismiss's description")
def the_display_sleeps_too(trace: Trace) -> Iterator[Finding]:
    """The Hub leaves the dashboard within ten minutes of sleep mode."""
    shown = believed(trace, DISPLAY, "playing")
    asleep = believed(trace, "input_boolean.bedroom_sleep_mode", "on")
    for span in overlap(shown, asleep):
        if span.seconds > 10 * MINUTE:
            yield (
                span.start,
                f"the dashboard stayed up {span.seconds / MINUTE:.0f} min into sleep",
            )


@rule(GUESSED)
def no_automation_fails(trace: Trace) -> Iterator[Finding]:
    """No automation, script or template logs an error."""
    ours = ("homeassistant.components.automation", "homeassistant.components.script")
    ours += ("homeassistant.components.template", "homeassistant.helpers.template")
    seen = set()
    deaf = later(trace.fault("offline:internet"), 5)
    for at, entry in trace.entries("log"):
        if entry["logger"].startswith(ours) and not any(at in s for s in deaf):
            if entry["message"][:80] not in seen:
                seen.add(entry["message"][:80])
                yield at, entry["message"][:200]
