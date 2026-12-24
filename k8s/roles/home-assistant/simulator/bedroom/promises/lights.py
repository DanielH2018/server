"""What the lights promise."""

from collections.abc import Iterator

from bedroom.promises.book import (
    LIT,
    HOUR,
    MINUTE,
    Finding,
    first_alarms,
    away,
    believed,
    fallback_wakes,
    lamp_acts,
    later,
    morning_resets,
    rule,
    sensed,
    started,
    wakes,
)
from bedroom.room import WINDOW_LUX
from bedroom.trace import Span, Trace, overlap, without

NIGHTLIGHT = 5.0  # percent
# Buttons that start the bedtime fade, or that act on the fan.
SETS_NO_LEVEL = ("button_2", "button_4", "BEDROOM_START_BEDTIME", "BEDROOM_BOOST_FAN")


@rule("bedroom_absence_off's description; docs/lighting-and-presence.md")
def an_empty_room_goes_dark(trace: Trace) -> Iterator[Finding]:
    """No light stays on for more than ten minutes in an empty room, or 30 after a wake window."""
    lit = trace.level().spans(lambda level: level > LIT, trace.start)
    empty = trace.place().spans(lambda place: place != "room", trace.start)
    # The FP300 holding presence for the running fan or the dog is accepted: docs/
    # lighting-and-presence.md, "No FP300 setting fixes this, and the operator accepted it".
    excused = later(
        trace.fault("presence-sticks", "offline:fp300", "zigbee"), 8 * MINUTE
    )
    excused += later(trace.down(), 8 * MINUTE)
    # bedroom_wake_ramp puts an empty room out 30 minutes after the window, on its next minute tick. The
    # ten minutes below are the end of that wait.
    excused += later(wakes(trace), 21 * MINUTE)
    # Asked for while the FP300 saw nobody, so nobody leaves the room to start the timer.
    seen = sensed(trace)
    unseen = [at for at in lamp_acts(trace) if not any(at in s for s in seen)]
    excused += [
        Span(at, min((s.start for s in seen if s.start > at), default=trace.end))
        for at in unseen
    ]
    for span in without(overlap(lit, empty), excused):
        if span.seconds > 10 * MINUTE:
            yield (
                span.start,
                f"lit for {span.seconds / MINUTE:.0f} min with nobody in the room",
            )


@rule("docs/lighting-and-presence.md, Dynamic morning wake")
def the_wake_light_reaches_full(trace: Trace) -> Iterator[Finding]:
    """An alarm's wake light is dim at the alarm and full half an hour after it."""
    for alarm in first_alarms(trace):
        window = Span(alarm - 16 * MINUTE, alarm + 32 * MINUTE)
        if (
            window.start < trace.start
            or window.end > trace.end
            or not _wake_is_fair(trace, window)
        ):
            continue
        at_alarm, full = trace.level().at(alarm - 1), _peak(trace, alarm + 30 * MINUTE)
        if not LIT < at_alarm <= 12:
            yield (
                alarm,
                f"the light is at {at_alarm}% when the alarm rings, not about 3%",
            )
        if full < 90:
            yield (
                alarm + 31 * MINUTE,
                f"the light only reaches {full}% half an hour after the alarm",
            )


@rule("docs/lighting-and-presence.md, Fallback wake")
def the_fallback_wake_reaches_full(trace: Trace) -> Iterator[Finding]:
    """On a weekday with no alarm, a 05:00 wake light is full by 05:46."""
    for five in fallback_wakes(trace):
        if any(five in s for s in later(trace.down(), MINUTE)):
            continue  # The wake starts when Home Assistant is back, and ends as much later.
        window = Span(five - MINUTE, five + 47 * MINUTE)
        if (
            window.start < trace.start
            or window.end > trace.end
            or not _wake_is_fair(trace, window)
        ):
            continue
        full = _peak(trace, five + 45 * MINUTE)
        if full < 90:
            yield five + 46 * MINUTE, f"the light only reaches {full}% by 05:47"


def _peak(trace: Trace, moment: float) -> float:
    """The brightest the room gets within two minutes of `moment`; the release may dim it at once."""
    around = [
        new for at, _, new in trace.level().changes() if abs(at - moment) < 2 * MINUTE
    ]
    return max([trace.level().at(moment), *around])


def _wake_is_fair(trace: Trace, window: Span) -> bool:
    """Whether the person was home, left the lights alone, and every device worked."""
    broken = [
        *away(trace),
        *trace.fault("lost-", "offline:light", "zigbee", "watch-frozen"),
        # A restart is no excuse unless Home Assistant is down as the window ends.
        *(s for s in trace.down() if s.end > window.end - 5 * MINUTE),
    ]
    touched = any(at in window for at in lamp_acts(trace))
    return not touched and not overlap([window], broken)


@rule("docs/lighting-and-presence.md: AL then leaves them alone until they turn off")
def a_hand_set_level_is_kept(trace: Trace) -> Iterator[Finding]:
    """A level the person set stays until they change it, leave, go to bed or are woken."""
    acts = lamp_acts(trace)
    unreachable = later(trace.fault("lost-", "offline:light", "zigbee"), 5 * MINUTE)
    for act in acts:
        name, args = next((n, a) for at, n, a in trace.acts() if at == act)
        # A bare "on" belongs to Adaptive Lighting.
        if (name, args[0]) == ("voice", "on") or str(args[0]).startswith(SETS_NO_LEVEL):
            continue
        from_afar = trace.place().at(act) != "room"
        # Button 1 inside a wake window goes back to the ramp.
        back_to_ramp = str(args[0]).startswith("button_1") and any(
            act in w for w in wakes(trace)
        )
        if from_afar or back_to_ramp or any(act in s for s in unreachable):
            continue
        settled = act + 15
        if any(act < t < settled for t in acts):
            continue
        level = trace.level().at(settled)
        # The ramp may pass a level brighter than its own, never one the person dimmed it to.
        passable = wakes(trace) if level >= trace.level().at(act - 1) else []
        if name == "voice" and args[0] != "off" and abs(level - args[0]) > 5:
            yield settled, f"voice {args[0]} left {level}%"
            continue
        ends = [trace.end, *(t for t in acts if t > act)]
        ends += [at for at, _, new in trace.place().changes() if new != "room"]
        ends += [at for at, _, new in trace.asleep().changes() if new]
        ends += [t for w in wakes(trace) for t in (w.start, w.start + 45 * MINUTE)]
        ends += [*trace.at_clock(5), *morning_resets(trace)]
        ends += [
            s.start for s in believed(trace, "input_boolean.bedroom_sleep_mode", "on")
        ]
        ends += [
            s.start
            for s in trace.fault("lost-", "offline:light", "zigbee", "presence-drops")
        ]
        end = min(t for t in ends if t > act)
        if level < LIT or end <= settled:
            continue
        for at, _, new in trace.level().changes():
            if new > level and any(at in w for w in passable):
                continue
            if settled < at < end and abs(new - level) > 5 and not _is_flash(trace, at):
                yield (
                    at,
                    f"{name} {args[0]} set {level}%, and it went to {new}% by itself",
                )
                break


def _is_flash(trace: Trace, at: float) -> bool:
    pulses = [t for t, _ in trace.entries("call", service="script.bedroom_alert_pulse")]
    return any(0 <= at - t < 15 for t in pulses)


@rule("bedroom_manual_light_detect's description; docs/lighting-and-presence.md, B1")
def lights_put_out_by_hand_stay_out(trace: Trace) -> Iterator[Finding]:
    """Lights the person turned off stay off until they ask, or until the morning."""
    acts = lamp_acts(trace)
    for act in acts:
        name, args = next((n, a) for at, n, a in trace.acts() if at == act)
        off = (name, args[0]) == ("voice", "off") or args[0] == "button_1_press_release"
        if (
            not off
            or trace.level().at(act - 1) < LIT
            or trace.level().at(act + 12) > LIT
        ):
            continue
        ends = [
            trace.end,
            *(t for t in acts if t > act),
            *(w.start for w in wakes(trace)),
        ]
        ends += morning_resets(trace)
        end = min(t for t in ends if t > act)
        # A kill can bring back a stale override; the operator chose no reset (role CLAUDE.md).
        killed = [
            t
            for t, d in trace.entries("ha", state="killed")
            if 0 < t - act < 16 * MINUTE
        ]
        for at, _, new in trace.level().changes():
            if act + 12 < at < end and new > LIT and not (killed and at > killed[0]):
                yield (
                    at,
                    f"{name} {args[0]} put the lights out, and they came on at {new}%",
                )
                break


def _sleep_taps(trace: Trace) -> list[float]:
    return [
        at for at, _, args in trace.acts("dial") if args[0] == "button_2_press_release"
    ]


@rule("docs/lighting-and-presence.md, B2")
def a_tap_on_sleep_puts_the_lights_out(trace: Trace) -> Iterator[Finding]:
    """Half a minute after a tap on Sleep the room is dark, until the person acts or a new wake."""
    unreachable = trace.fault("offline:light")
    broken = [
        *later(trace.fault("lost-", "slow", "zigbee"), 5 * MINUTE),
        *later(trace.down(), MINUTE),
    ]
    for tap in _sleep_taps(trace):
        # A bulb that is back by the end of the fade hears the "off".
        if any(tap in s for s in broken) or any(tap + 20 in s for s in unreachable):
            continue
        dark_from = tap + 30
        ends = [
            trace.end,
            *lamp_acts(trace),
            *(s.start for s in [*wakes(trace), *broken, *unreachable]),
            *morning_resets(trace),
        ]
        end = min(t for t in ends if t > tap)
        if end <= dark_from:
            continue
        if trace.level().at(dark_from) > LIT:
            yield (
                dark_from,
                f"the light is still at {trace.level().at(dark_from)}% after the tap",
            )
            continue
        for at, _, new in trace.level().changes():
            if dark_from < at < end and new > LIT:
                yield at, f"the tap put the lights out, and they came on at {new}%"
                break


@rule("SETUP.md and bedroom_alert_pulse: it never wakes you")
def nothing_brightens_the_room_of_a_sleeper(trace: Trace) -> Iterator[Finding]:
    """While the person sleeps, the light only rises for a wake or by their hand."""
    # From ten minutes in: nobody is asleep the moment they lie down.
    asleep = [
        Span(s.start + 10 * MINUTE, s.end)
        for s in trace.asleep().spans(bool, trace.start)
    ]
    changes = list(trace.level().changes())
    told = believed(trace, "input_boolean.bedroom_sleep_mode", "on")
    # Without Bedtime mode, a sleeper the FP300 finds again is an arrival (lighting-and-presence.md).
    arrivals = [
        at
        for at, old, _ in changes
        if old < LIT and not any(at in span for span in told)
    ]
    allowed = [
        *wakes(trace),
        *(Span(t, t + 20) for t in [*lamp_acts(trace), *arrivals]),
        *(Span(t, t + 20) for t in morning_resets(trace)),
    ]
    for at, old, new in changes:
        if new - old > NIGHTLIGHT and any(at in s for s in without(asleep, allowed)):
            yield at, f"the light rose from {old}% to {new}% while the person slept"


@rule("bedroom_presence_on's description")
def a_dark_room_lights_for_a_person(trace: Trace) -> Iterator[Finding]:
    """A person in a dark room has light within three minutes, unless they turned it off."""
    inside = overlap(
        sensed(trace), trace.place().spans(lambda p: p == "room", trace.start)
    )
    awake = overlap(inside, trace.asleep().spans(lambda a: not a, trace.start))
    dim = trace.reading(WINDOW_LUX, "0").spans(lambda v: float(v) < 85, trace.start)
    unlit = trace.level().spans(lambda level: level < LIT, trace.start)
    dark = overlap(overlap(awake, dim), unlit)
    excused = [
        *believed(trace, "input_boolean.bedroom_manual_off", "on"),
        *believed(trace, "input_boolean.bedroom_sleep_mode", "on"),
        *away(trace),
        *later(trace.down(), 2 * MINUTE),
        *trace.fault("offline:light", "zigbee"),
        *_already_there(trace),
    ]
    acts = lamp_acts(trace)
    for span in without(dark, excused):
        if any(0 <= span.start - act < 15 for act in acts):
            continue  # Dialled down to nothing, which engages no override.
        if span.seconds > 3 * MINUTE:
            yield (
                span.start,
                f"dark for {span.seconds / MINUTE:.0f} min around a person who is up",
            )


def _already_there(trace: Trace) -> list[Span]:
    """From waking, or from the end of an override, until the person next moves.

    Only an arrival or dusk lights the room, so a person already in it stays in the dark.
    """
    woke = [at for at, _, asleep in trace.asleep().changes() if not asleep]
    for override in ("bedroom_manual_off", "bedroom_sleep_mode"):
        woke += [s.end for s in believed(trace, f"input_boolean.{override}", "on")]
    moves = [at for at, _, _ in trace.place().changes()]
    return [
        Span(at, min((m for m in moves if m > at), default=trace.end)) for at in woke
    ]


@rule("docs/lighting-and-presence.md, the operator's 2026-12-22 ruling in #12958")
def the_bulbs_get_the_level_asked_for(trace: Trace) -> Iterator[Finding]:
    """A turn-on that names a level sends the bulbs that level."""
    group = ("light.bedroom_lights", ["light.bedroom_lights"])
    asked: tuple[float, float] | None = None
    # In journal order, because a call and what it sends share one instant.
    for at, kind, d in trace.journal:
        if kind == "call" and d["service"] == "light.turn_on":
            data = d["data"]
            if data.get("entity_id") in group:
                percent = data.get("brightness_pct")
                level = data.get("brightness", percent and percent * 2.55)
                asked = (at, level) if level and at >= trace.start else None
        elif kind == "bulb" and "brightness" in d["command"] and asked:
            sent = d["command"]["brightness"]
            if at < asked[0] + 1 and abs(sent - asked[1]) > 3:
                yield (
                    asked[0],
                    f"{asked[1] / 2.55:.0f}% was asked for and {sent / 2.55:.0f}% was sent",
                )
                asked = None


@rule("wake_brightness in lighting.jinja: a long gentle dawn that stays dim")
def a_wake_starts_gently(trace: Trace) -> Iterator[Finding]:
    """No bulb is told to rise above 12% in the first ten minutes of a wake, except by hand."""
    for alarm in first_alarms(trace):
        opens = alarm - 15 * MINUTE
        if opens < trace.start or any(
            0 <= act - opens < 600 for act in lamp_acts(trace)
        ):
            continue
        for at, d in trace.entries("bulb"):
            percent = d["command"].get("brightness", 0) / 2.55
            brighter = percent > trace.level().at(at) + 5
            if 0 <= at - opens < 600 and percent > 12 and brighter:
                yield at, f"a bulb was sent {percent:.0f}% as the wake began"
                break


@rule("script.bedroom_bedtime's description")
def bedtime_fades_the_light(trace: Trace) -> Iterator[Finding]:
    """At the watch's bedtime a lit room fades to the nightlight over half an hour, with no jump."""
    for bedtime, _ in trace.entries("call", service="script.bedroom_bedtime"):
        if any(0 <= bedtime - tap < 30 for tap in _sleep_taps(trace)):
            continue  # The tap's own fade is short, and holds off any other.
        before = trace.level().at(bedtime - 1)
        end = bedtime + 31 * MINUTE
        spoiled = [
            *(at for at in lamp_acts(trace) if bedtime < at < end),
            *(
                s.start
                for s in trace.fault("lost-", "slow", "offline:light", "zigbee")
                if s.start < end
            ),
            *(w.start for w in wakes(trace) if w.start < end < w.end + 30 * MINUTE),
        ]
        left = [
            at
            for at, _, new in trace.place().changes()
            if bedtime < at < end and new != "room"
        ]
        end = min([trace.end, end, *(t for t in spoiled if t > bedtime), *left])
        if before < 10 or bedtime < trace.start:
            continue
        for at in range(int(bedtime), int(end), 60):
            drop = trace.level().at(at) - trace.level().at(min(at + 60, end))
            if drop > 10:
                yield (
                    at,
                    f"the light fell {drop:.0f} points in a minute of the bedtime fade",
                )
                break
        else:
            if end == bedtime + 31 * MINUTE and trace.level().at(end) > NIGHTLIGHT:
                yield (
                    end,
                    f"the light is still at {trace.level().at(end)}% after the fade",
                )


@rule("bedroom_morning_reset: it repeats #2509")
def no_nightlight_by_day(trace: Trace) -> Iterator[Finding]:
    """For nine hours after the morning reset the room is not left at the nightlight, unless by hand."""
    dim = trace.level().spans(lambda level: LIT < level <= NIGHTLIGHT, trace.start)
    for reset in morning_resets(trace):
        chosen = [at for at in lamp_acts(trace) if reset - 4 * HOUR < at]
        end = min([trace.end, reset + 9 * HOUR, *(t for t in chosen if t > reset)])
        if any(t < reset for t in chosen):
            continue
        excused = [
            *later(trace.down(), 5 * MINUTE),
            *trace.fault("lost-", "zigbee", "offline:light"),
            *wakes(trace),
        ]
        for span in without(overlap(dim, [Span(reset + 5 * MINUTE, end)]), excused):
            if span.seconds > 10 * MINUTE:
                yield (
                    span.start,
                    f"still at the nightlight for {span.seconds / MINUTE:.0f} min by day",
                )


@rule(
    "docs/lighting-and-presence.md, A bulb that rejoins Zigbee copies the bulbs that stayed"
)
def the_bulbs_agree(trace: Trace) -> Iterator[Finding]:
    """Ten minutes after the last radio fault, the three bulbs give the same light."""
    apart = trace.bulbs().spans(lambda b: max(b) - min(b) > 8, trace.start)
    excused = later(
        trace.fault("lost-", "offline:light", "zigbee", "slow"), 10 * MINUTE
    )
    for span in without(apart, excused):
        if span.seconds > 2 * MINUTE:
            yield (
                span.start,
                f"the bulbs differ for {span.seconds / MINUTE:.0f} min: {trace.bulbs().at(span.start)}",
            )


@rule(
    "docs/lighting-and-presence.md, Manual light detect: a change counts only with a user"
)
def only_a_hand_sets_manual_off(trace: Trace) -> Iterator[Finding]:
    """The manual-off override turns on only when the person turns the lights off."""
    # A start may restore an older value; the operator chose no reset for it (role CLAUDE.md).
    acts = [*lamp_acts(trace), *started(trace)]
    for at, old, new in trace.state("input_boolean.bedroom_manual_off").changes():
        if (
            at >= trace.start
            and (old, new) == ("off", "on")
            and not any(0 <= at - t < 30 for t in acts)
            and not any(s.start <= at <= s.end for s in trace.down())
        ):
            yield at, "manual-off turned on, and nobody had touched the lights"


@rule("bedroom_apply_natural: read illuminance while the lights are off")
def the_automatic_level_ignores_the_lamps_own_light(trace: Trace) -> Iterator[Finding]:
    """In a dark room, asking for the automatic look gives a useful level, lamps on or off."""
    sleeping = [
        *believed(trace, "input_boolean.bedroom_sleep_mode", "on"),
        *wakes(trace),
        *trace.fault("lost-", "offline:light", "zigbee"),
    ]
    for at, name, args in trace.acts():
        asked = name == "dial" and args[0] == "button_1_hold_release"
        hour = trace.clock(at).hour
        if not asked or hour < 5 or any(at in s for s in sleeping):
            continue
        dark = float(trace.reading(WINDOW_LUX, "0").at(at - 1)) < 40
        level = trace.level().at(at + 10)
        if dark and LIT < level < 22:
            yield at + 10, f"{name} {args[0]} left {level}% in a dark room"
