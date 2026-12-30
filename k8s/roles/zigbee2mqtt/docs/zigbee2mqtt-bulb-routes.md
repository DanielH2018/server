# Why Bedroom Bulb Commands Fail

The three bedroom Hue bulbs take each command as one message to the Zigbee group `Bedroom Bulbs`.
The group command landed on 2026-12-26 and keeps the bulbs in step: all 43 checks from 2026-12-27 to
2026-12-29 agreed, and no bulb stayed on after an "off". The radio fault behind it is smaller but
unexplained: 2.9 failed frames per 100 delivered on 2026-12-29, against 19.5 on 2026-12-25 and under
1 on a healthy day.

This page records that fault and says how to measure it. From 2026-12-15 commands to the bulbs
failed far more often, two thirds of them to Right Light. The bulb often acts on the command, but its
acknowledgement is lost, so Home Assistant keeps the old state. Over the same days the Zigbee
coordinator's radio failed to deliver about one frame for every ten it delivered. The cause is not
proven. Every figure here is from the zigbee2mqtt log in Loki, read on 2026-12-22 unless a date is
given, and times are UTC.

## The failures start at the 2026-12-15 shutdown

The coordinator logs its radio counters every hour, in lines marked `NCP COUNTERS`. A failed frame
is one that no neighbour acknowledged after every MAC retry. The counter is one total for all
neighbours, so it cannot show which frames were bulb commands. The bulbs' own errors are mostly
`ROUTE_ERROR_MANY_TO_ONE_ROUTE_FAILURE`, which concerns the route back to the coordinator. The two
rose together, and the logs do not show whether one causes the other. The table counts all three
by UTC day:

| Day | Failed bulb commands | Bulb route errors | Failed frames per 100 delivered |
|---|---|---|---|
| 2026-11-23 to 2026-12-14, worst day | 5 | 11 | 0.8 |
| 2026-12-15 | 12 | 22 | 1.6 |
| 2026-12-16 | 21 | 70 | 3.0 |
| 2026-12-17 | 28 | 99 | 5.6 |
| 2026-12-18 | 39 | 79 | 9.6 |
| 2026-12-19 | 56 | 182 | 11.0 |
| 2026-12-20 | 55 | 113 | 10.5 |
| 2026-12-21 | 59 | 126 | 8.8 |

The operator powered both servers off by hand on 2026-12-15, from 15:39 to 20:12. The last counter
line before the shutdown shows 0 failed frames in the hour, and the first one after it shows 32.
Link quality also changed over the next day: the AirGradient and Air Purifier plugs fell from
about 200-220 to 160-180, and the `Aqara T1` rose from about 130 to 190. Something physical near the
coordinator, the servers or the router probably changed in that window, but the logs cannot show
what.

A second step shows in another counter, `NWK_FRAME_COUNTER_FAILURE`, read on 2026-12-28. It read 6
in the hour to 04:13 on 2026-12-17 and 42 in the hour to 05:13, and it stayed high. Per 6 hours it
read 13 to 129 from 2026-12-04 to 2026-12-09, 7 to 30 from 2026-12-10 to 2026-12-13, and 114 to
658 from the middle of 2026-12-17 to 2026-12-27. It is a step in the counters, not a proven second
event, because a worsening link could also raise it. The operator recalls moving or adding nothing
near the coordinator that evening. The same counter rose to 80 in the 6 hours to 06:00 on
2026-12-15, before the shutdown.

## What the logs rule out

- **The desk surge strip's traffic.** Its reporting was throttled on 2026-12-18 and its traffic
  fell to about a quarter, but failures did not fall.
- **The desk's electrical load.** Since 2026-12-17, daytime hours with the desk drawing under 15 W
  fail as often as hours above 50 W, though only six hours were under 15 W.
- **The adapter disconnects.** The rise starts a day before the 2026-12-16 one, and a socket reset
  on 2026-12-05 caused no rise. [Why Zigbee2MQTT Restarts](zigbee2mqtt-restarts.md) explains each
  disconnect.
- **The bulb firmware update of 2026-11-29.** The bulbs' link quality fell from about 190 to 130
  that day, but failures stayed under 1 per 100 for two more weeks.
- **A busy channel at the coordinator.** The counter for "channel not clear"
  (`PHY_CCA_FAIL_COUNT`) stayed at 0 to 7 a day through the rise. This says nothing about
  interference at the bulbs' end. The count may also understate a busy channel, because
  zigbee-herdsman sets the radio's `CCA_THRESHOLD` to 0 at each start.

Failures concentrate between 07:00 and 22:00 local time. Since 2026-12-15 no ping to the bulbs has
failed between 23:00 and 07:00 local time.

## The Zigbee channel is 11, and the Wi-Fi channel is unread

Zigbee channel 11 is centred on 2405 MHz, inside 2.4 GHz Wi-Fi channel 1 and clear of Wi-Fi
channels 6 and 11 at 20 MHz width. The config sets no channel, so Zigbee2MQTT uses its default of
11. At each start the adapter library compares that with the radio and logs a line starting
`Configured channel` when they differ. Every start from 2026-11-26 to 2026-12-20 logged
`started (resumed)`, and none logged a mismatch.

No host can read the 2.4 GHz Wi-Fi channel: both servers join the access point on 5 GHz channel
157, and the Pi's Wi-Fi is down. The router's admin page has it. A router set to choose its
channel automatically can move to channel 1 at any restart.

## What to try, in order

1. **Undo what the shutdown changed.** If the coordinator, a server, the router or a cable near
   them moved on 2026-12-15, put it back. Ask what changed about 04:00 UTC on 2026-12-17 too.
2. **Move Wi-Fi off channel 1.** If the router's 2.4 GHz radio is on channel 1, on automatic or at
   40 MHz width, fix it to channel 11 at 20 MHz. Changing the Zigbee channel instead can force
   devices to re-pair.
3. **Add a mains-powered Zigbee router** between the coordinator and the bedroom, or move the
   coordinator closer.

Change one thing at a time, then measure for three full days with the lights in normal use. A few
quiet hours prove nothing: the 2026-12-18 fix was accepted on about four.

## Measure it

No bulb answers a group command, so a bulb that missed one logs nothing. *Check that the bulbs
agree* below therefore decides whether a change worked.

The radio's failed frames per 100 delivered are supporting evidence. A healthy day reads under 1.
Ignore the newest row, because it is the day still in progress, and read three full days that began
after the change, with the lights in normal use. A day with the lights barely used reads 0 whatever
the state of the network, as 2026-12-11 to 2026-12-14 did. The total covers every neighbour, so it
cannot pass or fail a change on its own:

```bash
uv run python scripts/diagnostics/probe.py loki-query --since 3d --step 1d --timeout 60 \
  '100 * sum(sum_over_time({namespace="homelab",container="zigbee2mqtt"} |= "NCP COUNTERS" | regexp `COUNTERS\] (?:\d+,){5}(?P<failed>\d+),` | unwrap failed [1d])) / sum(sum_over_time({namespace="homelab",container="zigbee2mqtt"} |= "NCP COUNTERS" | regexp `COUNTERS\] (?:\d+,){3}(?P<delivered>\d+),` | unwrap delivered [1d]))'
```

The counter order is `EmberCounterType` in zigbee-herdsman's
[`ember/enums.ts`](https://github.com/Koenkk/zigbee-herdsman/blob/v11.3.0/src/adapter/ember/enums.ts).

## Check that the bulbs agree

A failed command is not the same as a wrong light: the bulb often acted, and only its reply was
lost. `automation.bedroom_bulb_check` therefore reads the three bulbs at 14 and 44 minutes past each
hour while the lights are on, and logs whether they agree. This prints, for each UTC day, the
share of checks in percent that found a bulb out of step with the others:

```bash
uv run python scripts/diagnostics/probe.py loki-query --since 3d --step 1d --timeout 60 \
  '100 * (sum(count_over_time({namespace="homelab",container="home-assistant"} |= "Bulb check: out of step" [1d])) or vector(0)) / sum(count_over_time({namespace="homelab",container="home-assistant"} |= "Bulb check: " [1d]))'
```

A read can fail too, and the check then compares the state Zigbee2MQTT last assumed. This counts the
failed reads for each UTC day. A check sends three to each bulb:

```bash
uv run python scripts/diagnostics/probe.py loki-query --since 3d --step 1d --timeout 60 \
  'sum(count_over_time({namespace="homelab",container="zigbee2mqtt"} |~ `Publish .get. .* to .(Left Light|Right Light|Lamp). failed` [1d])) or vector(0)'
```

A bulb that misses an "off" is the worst case, because the room looks dark to Home Assistant.
`automation.bedroom_lights_off_retry` sends each "off" twice, 10 s apart, and logs a bulb that still
answers `on`. This prints those lines, and there should be none:

```bash
uv run python scripts/diagnostics/probe.py loki-query --since 3d --timeout 60 \
  '{namespace="homelab",container="home-assistant"} |= "Bulb still on after two offs"'
```

Two log lines show that the coordinator could not send a group command at all, for example because
too many went out within 9 s. Zigbee2MQTT writes both:

```bash
uv run python scripts/diagnostics/probe.py loki-query --since 3d --timeout 60 \
  '{namespace="homelab",container="zigbee2mqtt"} |~ `Bedroom Bulbs. failed|Delivery of MULTICAST failed`'
```

The radio's own state does not depend on the group: read it from the failed frames per 100 delivered
under *Measure it*, and from the share of reads that fail. When those move and the share of checks out
of step moves with them, the radio changed. When only the checks move, the group did it.

## Why it works this way

- **Before the group, a count of failed commands decided.** Each bulb got its own command and
  answered it. This prints that count for the three bulbs for each UTC day, newest last. It leaves
  out the reads, and it reads about 0 for the group. The time on each row is the end of the day it
  counts. A change had worked when the three full days after it each read 5 or less, which was the
  worst day before the shutdown:

  ```bash
  uv run python scripts/diagnostics/probe.py loki-query --since 3d --step 1d --timeout 60 \
    'sum(count_over_time({namespace="homelab",container="zigbee2mqtt"} |~ `Publish .set. .* to .(Left Light|Right Light|Lamp). failed` [1d])) or vector(0)'
  ```
