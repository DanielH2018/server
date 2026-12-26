# The simulated bedroom

`simulator/` plays made-up days through the shipped Home Assistant files and reports each promise the
bedroom breaks, such as "no light stays on in an empty room". It adds what the other tests leave out:
restarts, sensor dropouts, lost Zigbee replies, and several automations acting on the same minute.

It runs on this machine alone. It calls no live service and deploys nothing.

## Run it

```bash
uv run python k8s/roles/home-assistant/simulator/bedroom_sim.py hunt --days 40 --out /tmp/bedroom
```

| Command | What it does |
|---|---|
| `list` | Prints every promise with its source, every event and every fault |
| `hunt` | Plays random days, two at a time, and shortens a few examples of each broken promise |
| `play <seed or file>` | Plays one day. `--events` prints it, `--journal <file>` writes everything that happened |
| `shrink <seed or file> --rule <promise>` | Cuts a day to the fewest events that still break that promise |
| `known` | Plays each fault in `simulator/bedroom/known.py` against a commit that had it, then against this checkout, and says which are still there |

`--ref <commit>` plays the files of another commit. `--faults 0` plays days on which every device works.
A day takes 5 to 15 seconds of CPU, and the first run downloads Home Assistant into uv's cache. A seed
always gives the same day and the same result.

**A broken promise is a lead, not a finding.** Read the automation before you report one. The cause can
be a device modelled wrongly or a promise the house never made.

## What runs

The days run in Home Assistant's own core, at the version `templates/Dockerfile.j2` ships, with the
Adaptive Lighting release the house has. Writing the automations' logic again in Python would only
repeat the author's reading of them, and most faults here live in what Home Assistant does between two
automations: trigger order, `for:` timers across a restart, `mode: restart`, restored states.

| Part | Job |
|---|---|
| `bedroom_sim.py` | Prepares Home Assistant's environment with uv, then starts `bedroom/cli.py` in it |
| `bedroom/batches.py` | Runs `hunt`'s days in worker processes, and ends them after each batch to free their memory |
| `bedroom/clock.py` | An event loop that jumps from one timer to the next, so a day needs no waiting |
| `bedroom/room.py` | The room itself: bulbs, fan, plug, person, readings and radio faults. It outlives a restart |
| `bedroom/home.py` | Boots, stops and kills Home Assistant with the shipped files |
| `bedroom/log.py` | Copies every error Home Assistant logs into the day's journal |
| `stand_ins/` | Two integrations that show the room to Home Assistant in place of MQTT and the vendors' clouds |
| `bedroom/day.py` | The events and faults a day can hold, and the random generator |
| `bedroom/promises/` | The promises |
| `bedroom/shrink.py` | Shortens a day |

The Home Assistant half needs its own Python environment, so CI does not run it. CI runs
`simulator/tests/`, which checks each promise against a hand-written good day and bad day.

## Add a promise

Write a function in `lights.py`, `alerts.py` or `house.py` under `bedroom/promises/`:

```python
@rule("docs/lighting-and-presence.md, Absence")
def an_empty_room_goes_dark(trace: Trace) -> Iterator[Finding]:
    """No light stays on for more than ten minutes in an empty room, or 30 after a wake window."""
```

1. Name the source in `@rule(...)`: the doc line or the automation's description that makes the promise.
   Write `GUESSED` when nothing does, and `list` shows it as a guess.
2. Judge the room, not Home Assistant's belief about it. `trace.level()`, `trace.fan()` and
   `trace.place()` are true. `trace.state(entity)` is what Home Assistant held.
3. Leave out what the operator accepted, with the doc that accepts it in a comment, and add its day to
   `simulator/tests/test_bedroom_sim_excuses.py`.
4. Add a good day and a bad day to `simulator/tests/test_bedroom_sim_rules.py`. The test fails while a
   promise has none.

## Add a device

1. Give it a starting value in `_start_readings` in `bedroom/room.py`, and a unit in `UNITS` if it has
   one. `source()` names the outage that takes it down.
2. If automations command it, add its real behaviour to `Room`, with the delay before its reply.
3. Show it in `stand_ins/bedroom_sim/__init__.py` as the entity the live house has.
4. If the generator should change it, add that to `random_day` in `bedroom/day.py`.

A start fails when a shipped file names an entity the simulated house lacks
(`simulator/bedroom/home.py:missing_entities`), so a new device cannot be forgotten.

Use made-up times. This repository is public, so no real presence, sleep or absence time goes in a day.

## What it cannot show

- **Why a radio fails.** A fault says that a reply was lost, never how often that happens in the house.
- **What a push looks like**, or whether the phone made a sound. It checks that the message was sent.
- **The dashboard** and anything else a person looks at.
- **Vendors' behaviour.** The DREO fan answers after 6 seconds and a bulb after 0.3. The FP300 loses a
  still sleeper after 40 minutes, then finds them for 4 minutes in every 84. The real ones vary.
- **A setting kept outside git**, such as a Zigbee2MQTT device option or a helper changed in the UI.
