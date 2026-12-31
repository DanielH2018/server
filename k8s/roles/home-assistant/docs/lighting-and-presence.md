# home-assistant — lighting and presence

Presence detection, the adaptive-lighting stack, the single-guarded-writer mediator,
and the bedtime/wake routines that drive them.

An automation's `entity_id` comes from its `alias` (slugified) at first creation, not from its `id`.
`bedroom_fan_temperature` (id) is `automation.bedroom_fan_temperature_control` in the state machine
and the recorder DB. Query by the alias slug when you check whether an automation loaded.

## The Tap Dial

- **The button map.** A Hue Tap Dial (RDM002) drives the `light.bedroom_lights` group and the
  tower fan.
  - **B1 (Power):** a press smart-toggles — on runs `bedroom_apply_natural` ungated; off turns the
    lights off and sets manual-off. A hold resets to auto: it clears overrides and re-syncs
    lux-gated via `bedroom_apply_natural_gated` plus the fan. Both resume a wake light that a
    hand-set level had stopped.
  - **B2 (Sleep):** a press runs `script.bedroom_bedtime` with `lights_out`. When the lights are on,
    they fade to the nightlight and are off about 20 s after the press; when they are off, they stay
    off. A hold toggles sleep — in sleep mode with the lights on,
    it turns the lights off (stays in sleep mode, fan quiet); otherwise it calls
    `scene.bedroom_nightlight` and clears manual-off. So a hold after a press brings the amber light
    back. The bedtime routine is on the press because it is the nightly gesture.
  - **B3 (Fan character):** a press toggles fan oscillation (sweep↔fixed via `fan.oscillate`). A
    hold stops the fan — engages fan-manual and calls `bedroom_fan_set`.
  - **B4 (Fan):** a press sets auto — clears fan-manual, calls `bedroom_apply_fan`, and closes the
    light-dial window. A hold opens or closes the light-dial window (`timer.bedroom_light_dial`).

  Manual taps are ungated by design — the lux gate lives on the presence path and the reset hold
  (see *The lux gate* below).
### Events and exit from sleep

- **Match button actions on the `*_press_release`/`*_hold_release` events**, not
  `*_press`/`*_hold` (verified live). A tap fires `button_N_press` → `button_N_press_release`, but a
  HOLD fires `button_N_press` (!) then repeats `button_N_hold` then `button_N_hold_release`. The
  release events are mutually exclusive, exactly one per gesture.
- The dial emits `dial_rotate_<dir>_<slow|fast|step>` (caught by the substring match) alongside
  `brightness_step_*`, and each button emits `button_N_press` and `button_N_hold` before its
  `_release`. No branch handles those, and `bedroom_tap_dial_control`'s condition drops them before
  they take one of its 10 queue slots.
- **B1 calls `script.bedroom_exit_sleep` first**, clearing `sleep_mode` and AL sleep mode, so a
  stuck `sleep_mode` cannot make `apply_natural` serve the amber nightlight. Inside the wake window
  it also resumes a stopped wake light. B2 deliberately does not exit sleep.
- **B4 is fan-only**: it clears the `sleep_mode` flag (frees `apply_fan` from its sleep limits, floor
  L2 to L4 and ceiling L5) but does not touch AL sleep or the lights. Clearing AL sleep makes AL turn
  the lights on by itself, asynchronously.

### The dial drives the fan unless the light-dial window is open

- **Each turn steps the fan ±1 level** through `script.bedroom_fan_nudge`, because the operator turns
  the dial mostly for the fan.
- **A B4 HOLD opens `timer.bedroom_light_dial`**, a 5-min sliding window. While the window is
  `active`, the dial steps the brightness ±12% instead, and each turn restarts the window. The dial
  goes back to the fan on expiry, on a second B4 hold, or on a B4 tap. The timer's `active` state is
  the window, so the window is closed after any HA restart.
- **A right turn while the lights are off** lights them through
  `script.bedroom_set_natural_brightness` at the step's brightness. That script sets Adaptive
  Lighting's color and arms the color tracker, so `bedroom_color_track` does not read the color as
  manual.
- **The fan step reads an accumulator**, `input_number.bedroom_fan_expected_level`, not the laggy
  DREO cloud percentage, so rapid turns add up. An app or remote change sets fan-manual but leaves
  the accumulator stale. So the first turn after 30 s without a nudge re-seeds it from the live fan
  level; 30 s outlasts the ~6 s DREO ack. `fan_nudge_level` clamp math is a tested macro.
- **A turn engages `bedroom_fan_manual` and ignores the night/sleep caps.** You are in control until
  a B4 tap, a wake, or a 09:00 reset on a day with no wake clears the override. That includes a bump
  of the dial in bed at night.
- **Queued steps must not undo a button.** Each fan step starts `script.bedroom_fan_nudge` with
  `script.turn_on` rather than waiting on the DREO cloud ack, and the nudge's own queue (`max: 30`)
  holds a burst in order. So the B1 hold, B3 hold and B4 tap branches stop
  `script.bedroom_fan_nudge` (clearing its queue) before they set the fan.

After an unclean shutdown, such as a node power-off, HA restores a stale `input_boolean` snapshot, so
an overnight override can come back until the 09:00 or alarm morning reset clears it.

## The lux gate

- **The gate:** `in morning window OR T1 illuminance < 90`. It passes regardless of ambient light
  during the 45-min wake window, then gates on darkness. Both callers read
  `binary_sensor.bedroom_auto_light_allowed` (templates.yaml). Its 90 lux is in two places that must
  stay equal: `auto_light_allowed` in `lighting.jinja` and `below:` in the trigger of
  `bedroom_presence_on`. `tests/lighting/test_lux_gate_sync.py` fails when they differ.
- **The window** is `binary_sensor.bedroom_in_wake_window`, which counts the real alarm and the 05:00
  fallback wake alike (*Morning wake* below).
- **The callers.** `bedroom_presence_on` and the morning reset call `script.bedroom_apply_natural`.
- **`auto_light_allowed` takes a `dark_fallback` argument.** The T1 reports only on change, so it
  parks at `unknown` after an HA restart or a Z2M rename. The caller passes
  `is_state('sun.sun', 'below_horizon')`, so a stable dark room still gets light.
- **Pick the threshold from data, not by scaling.** Pair the T1 series against `light.bedroom_lights`
  history and keep only the samples taken while the lights were OFF. Scoring a candidate by how well
  it agrees with a sensor the bulbs light rewards that contamination.
- **The threshold stays clear of the bulb band.** The T1 reads about 49 dark and 79 lit, so a gate
  value inside that band makes the gate react to its own lights. Real daylight runs into the
  hundreds.
- **The 90 is a first cut from a thin sample** (23 h, one weather pattern, one lights-off night
  sample). Retune it from the recorder history with the same lights-off filter.
- **`natural_brightness` still reads the FP300's scale.** It dims the auto-on brightness across
  `lux / 75` (lighting.jinja), so do not resync that 75 to 90. Moving it to the T1 needs its slopes
  recalculated.

## Aqara T1 ambient light sensor

- **`sensor.aqara_t1_illuminance` is the gate's sensor.** It is mounted near the desk, clear of the
  bedroom bulbs' cones. A light switch moves it by about 30 lx and moves the FP300 by about 550 lx.
  The presence-triggered desk lamp beside it did not measurably change its reading.
- **Z2M runtime state is not in git**, and a re-pair wipes it. Re-apply with
  `zigbee2mqtt/Aqara T1/set`, as the `z2m-device-setting` skill says. `detection_period: 5` s is the
  factory default, and reports land 2-9 s after a light switch.
- **Watch its battery.** The fast `detection_period` is the aggressive end for the CR2450.
  `binary_sensor.bedroom_t1_battery_low` alerts through the threshold engine at 25%.
- **It is not in `bedroom_sensor_offline_alert`**, because it reports only on change and would trip
  Z2M's passive availability timeout in a stable room.
- **Its entity parks at `unknown` after a Z2M rename or an HA restart**, because a rename republishes
  the MQTT-discovery configs and clears the state. Anything that reads this sensor must tolerate
  `unknown`; in a stable room that is a normal steady state.
- `probe.py ha verify-entities` never reads state values, so an `unavailable` or `unknown` entity
  counts as present while its integration provides it. An entity Home Assistant only restored
  (`restored: true` in its attributes) counts as gone, and that covers every MQTT entity until the
  broker answers after a restart.

## Presence and absence

- **The callers.** Presence (FP300), the `input_boolean.bedroom_manual_off` override and the morning
  reset live in the same automations file. `bedroom_presence_on` and the morning reset both call
  `script.bedroom_apply_natural`.
- **`bedroom_presence_on` does nothing while `sleep_mode` is on.** Getting up overnight leaves the
  room dark, and a B2 hold brings the nightlight back.

### A bright room stays off, and only a button gets an answer

- Someone who walks into a room at or above the lux gate gets no light and no flash
  (operator, 2026-12-25).
- **The Tap Dial button-1 HOLD still flashes.** The "reset to auto" branch in
  `bedroom_tap_dial_control` calls `script.bedroom_blip` (off -> 15% warm 2700K ~1s -> off) when its
  lux-gated apply leaves the lights off: `bedroom_auto_light_allowed` is off, the sun is up, and the
  lights were already off before the reset. `was_off` is a snapshot taken before the apply, so a
  reset that turns a lit light off does not flash as well.
- **A button 1 hold also lights when the sun is down.** `script.bedroom_apply_natural_gated` lights
  when the lux gate allows or `sun.sun` is `below_horizon`, because an illuminance reading can be old.
  The hold's blip carries the exact complement, so a reset never lights and blips. The automatic
  `presence_on` gate does not use this path.

### Absence

- **`bedroom_absence_off` turns the lights off 5 min after the FP300 reads empty**
  (`for: 00:05:00`). The 5 min de-flap the FP300's brief false absences on a stationary person, and
  the device settings alone did not end them.
- The wake window blocks it. *After the wake* below has what turns the lights off then.

### The FP300's settings and its accepted limits

The FP300's settings are Z2M device settings, which are not in git.
*[Zigbee device settings](zigbee-device-settings.md)* holds the values and the script that applies
them.

- **It holds a stationary person with `presence_detection_options: mmwave`, `motion_sensitivity: high`
  and `absence_delay_timer: 60`.** PIR sees only motion.
- **The running tower fan holds `presence` `true` in an empty room,** so
  `bedroom_absence_off` does not fire. **No FP300 setting fixes this, and the operator accepted it.**
  `ai_interference_source_selfidentification: ON` had no effect, and no sensitivity setting separates
  the running fan from a person.
- **The dog also holds `presence`,** because the mmwave radar reads a pet as an occupant.
- **The consequence is that the bedroom lights stay on while someone is home but out of the room**
  with the fan running or the dog inside. Do not retune the FP300 to chase it. The wake ramp is gated
  on `person.daniel`, not the FP300, so it is unaffected.
- **A change of `motion_sensitivity` causes a ~26 s false `presence: false` blip.** The blip can
  switch the lights off once while you tune.

## Manual override

**Manual light detect: a change counts only with a user.** `automation.bedroom_manual_light_detect`
makes an app or dashboard turn-off of `light.bedroom_lights` engage
`input_boolean.bedroom_manual_off`, and a manual turn-on clear it. It is the same override the Tap
Dial's power button (B1) sets, with the same symmetry: off engages, on clears.

- **Without it, `bedroom_presence_on` relights the room about 30 s after an external "off".** The
  bulbs going dark drop the FP300 illuminance below the gate.
- It counts a change as manual only when `context.user_id` is not none. The dashboard and the
  companion app set a `user_id`, and no automation does. `parent_id is none` cannot tell the two
  apart, because an automation started by an MQTT, time or time_pattern trigger runs in a root
  context (#8384).
- The known miss is a light change made outside HA (the Z2M frontend, a direct Zigbee bind), which
  carries no `user_id`. No such bind exists.
- `bedroom_fan_manual_detect` keeps its `parent_id` test, because the DREO RF remote has no
  `user_id` and its expected-level check covers the self-echo.
- A `from_state` unavailable/unknown guard stops an HA-restart group recompute from clearing the
  override.

## Adaptive Lighting

- **Adaptive Lighting is a Marketplace dependency.** `configuration.yaml` declares
  `adaptive_lighting:` for the bedroom group, and the integration code installs through Marketplace
  into `custom_components/adaptive_lighting/` on the config PVC. Install it BEFORE you deploy, or HA
  logs "integration not found" and skips the block. A full restart loads a newly added custom
  component, and a YAML "Quick Reload" does not.
- **AL takes the lights only from a bare turn-on or a wake release.**
  `adapt_only_on_bare_turn_on: true` makes a turn-on that names a brightness or a color keep it, and
  marks the bulbs manually controlled. AL then leaves them alone until they turn off or the wake
  ramp releases them. Without the option, AL replaces both values on every turn-on from off.
    - **A script or a scene names both brightness and color.** Naming one pauses AL for both, so the
      bulb keeps its last value for the other. A 50% set in the app from off therefore comes on at 50%
      in the last color.
    - **A bare turn-on gets AL's level.** A plain "on" from the app or the dashboard gives about 100%
      by day and 1% while AL's sleep switch is on.
- **`bedroom_color_track` writes only while AL is paused for color.** It reads
  `manual_control_color`, because its own write would pause an AL that is driving the lights.
    - **It sends only when the color has moved.** It looks every 15 min and writes when AL's color is
      50 K or more from what some bulb shows (`color_step_due`), so it sends nothing after sunset or
      around midday (operator, 2026-12-25: every write is a radio command). Each write fades over
      890 s. A bulb that `bedroom_bulb_check` finds behind the others gets the next one.
    - **After a hand dim, AL is paused for color too.** The color then stays where it was until the
      lights turn off, unless a script had set it.
- **AL drives `light.bedroom_bulbs` as one light.** AL takes only a light with an `entity_id`
  attribute for a group, and `expand_light_groups: false` stops it from opening one. AL sees a
  command only when it names a light on its own list, and no command names a bulb.

### Lights keep their owner through an HA restart

AL keeps its pause list in memory only, and adapts every lit bulb as it loads.
`bedroom_al_pause_persist` keeps the pause.

- **The record.** `input_text.bedroom_al_paused_bulbs` holds `light.bedroom_bulbs` while AL is paused.
  The automation calls `homeassistant.save_persistent_states` after each change, because HA otherwise
  saves helpers every 15 min and the pod never stops cleanly.
- **The load.** AL loads with `only_once: true`, so it adapts nothing by itself. The automation waits
  up to 60 s for Zigbee2MQTT to report the lights. It pauses AL again when the record says so and the
  lights are not off, and sets `only_once: false`. AL adapts the lights it owns at that moment. A
  reload of the AL integration alone takes the same path.
- **What it does not restore.** The record does not say which of brightness and color was paused,
  so a bulb that was paused for one comes back paused for both.

## The Zigbee group and its repairs

**One radio message reaches all three bulbs.** The only member of `light.bedroom_lights` is
`light.bedroom_bulbs`, Zigbee2MQTT's group `Bedroom Bulbs`, so every script, the app and Adaptive
Lighting send one command for the three.

- **No bulb answers.** Zigbee2MQTT shows all three as changed once the message is out, so a bulb that
  missed it looks right in HA until something asks it. `bedroom_lights_off_retry` asks after each
  "off".
- **`bedroom_bulb_check` asks each bulb twice an hour** while the lights are on, writes one log line
  and changes no light. `k8s/roles/zigbee2mqtt/docs/zigbee2mqtt-bulb-routes.md` counts the lines.
- **After a bulb answers, the group copies it.** `light.bedroom_lights` then shows that bulb's level
  and color, not the mean of the three. It reads `off` only when all three do.
- **Its bulbs are in its `group_entities` attribute.** Home Assistant's own group,
  `light.bedroom_lights`, lists its member in `entity_id` instead, and `expand()` opens only that
  kind. A template that needs the bulbs reads `state_attr('light.bedroom_bulbs', 'group_entities')`.
- **The group lives in Zigbee2MQTT, not in git.** `k8s/roles/zigbee2mqtt/CLAUDE.md` has how to make it
  again. Without it, `light.bedroom_lights` is unavailable and no automation lights the room.

### An "off" is sent again

A bulb that missed the "off" stays lit while HA reads all three off. `bedroom_lights_off_retry`
repairs it.

- **What it does.** 10 s after the group is turned off, it sends "off" once more whatever HA shows,
  and asks each bulb for its state. While one answers `on`, it repeats every 10 s, for up to 2 min.
- **What starts it.** A `light.turn_off` call that names `light.bedroom_lights`. The mediator, the
  blip, the Tap Dial, the app and the dashboard all send one, so a new caller needs no change. An
  "off" sent to an area, or a `light.toggle`, does not start it.
- **What stops it.** Any `light.turn_on` of the group or of a bulb.
- **It sets manual-off when Zigbee2MQTT could not send a person's "off".**
  `bedroom_manual_light_detect` needs a `user_id`, and the resend carries none.
- **`bedroom_color_track` does not write while the FP300 reads `off`,** so a bulb that is still
  falsely `on` after the last retry is not relit in an empty room.
- **An arrival still lights the room.** When the reply stays lost past the retries, the group reads
  `on` in a dark room. The `lights_lit` macro does not believe an `on` above 10% that has not changed
  for 3 min while the FP300 reads under 1 lx.

### A bulb that rejoins Zigbee copies the bulbs that stayed

A bulb misses every command sent while it is off the mesh, and `light.bedroom_lights` shows no
mismatch, because the group ignores an unavailable member. When one bulb comes back,
`bedroom_bulb_rejoin_sync` waits 5 s, then writes the other bulbs' state, brightness and color to
that bulb only. It retries for up to about 35 s until the bulb matches.

- **It reads the peers back first.** HA shows a peer as the last group command left it, whether or not
  the peer obeyed. Before the copy, the automation publishes a `get` to `zigbee2mqtt/<ieee>/get` for
  each peer and waits 3 s for the bulbs' own reports. A peer whose read-back is also lost still holds
  its stale state.
- **When it does nothing.** No other bulb is reachable, the reachable ones disagree, or none of them
  had held its state for 30 s. The 30 s rule covers a Zigbee2MQTT restart, which brings all three
  back within about 5 s. Its cost is that a bulb returning within 30 s of a light change is not
  repaired.
- **During a fade or a scene.** Zigbee2MQTT reports a command's end state at once, so the bulb goes
  straight to where its peers are heading. Each retry reads the peers again, so a later command wins.
- **Home Assistant restart.** A bulb still away when HA starts is repaired on its return, through
  `unknown`. A bulb that returns while HA is down is not repaired.
- **Other automations.** `bedroom_presence_on` does nothing while a stale bulb holds the group `on`,
  so an arrival in the seconds before the sync turns that bulb off leaves the room dark.
  `bedroom_absence_off` writes the group, and the sync then copies `off`.
- **Adaptive Lighting.** AL drives the group, so a write to one bulb does not pause it.

## The mediator is the single guarded writer

Automatic writes of `light.bedroom_lights` go through `script.bedroom_lights_set(reason)`, and a
fan-off goes through `script.bedroom_fan_set`. **Add a writer = route it through the mediator, or
declare it in `state/sanctioned_writers.yml`.** The `validate-ha-config` hook fails CI on a new
automation that writes an actuator directly.

- **The light gate is the tested `light_decision(reason, …)` macro** in `lighting.jinja`: `presence`
  is gated (manual_off/sleep/home/presence/lux/light-off), `wake` yields to a level set by hand
  (*A level set by hand* below), and `natural`/`off` pass through, so the caller pre-gates. The
  mediator delegates to `apply_natural`, `apply_wake` and `light.turn_off`.
- `bedroom_fan_set` arms `expected_level=0`, then calls `fan.turn_off`.
- **Exempt writers, declared in `sanctioned_writers.yml`:** the manual Tap Dial (by design: it is
  intentional, and its brightness dial is a latency-sensitive relative step), `apply_natural_gated`,
  `bedroom_blip`, `bedroom_color_tracking`, `bedroom_bulb_rejoin_sync`, `bedroom_lights_off_retry`
  and `bedroom_fan_startup_reconcile`.
- **`reason: "off"` MUST stay quoted.** Unquoted `off` is YAML `false`, a silent no-op.
- **Every `bedroom_lights_set` call passes a quoted `reason` from `MEDIATOR_REASONS`**
  (`mediator_reason_errors` in `ha_state_checks.py`). Add a new reason to `MEDIATOR_REASONS` when you
  add one to the mediator.

## The natural lighting dispatcher

`script.bedroom_apply_natural` (`files/scripts/lighting.yaml`, shipped verbatim, and an edit rolls
the pod) sets the bedroom group to what it would be with no manual intervention right now. It is an
ordered `choose:` of time-based exceptions, with AL color plus ambient-fill brightness
(`natural_brightness(hour, illuminance)`) as `default:`.

- **The nightlight comes first.** `scene.bedroom_nightlight` applies when `bedroom_sleep_mode` is on
  or it is 00:00–05:00, so a presence re-trigger does not blast you (it yields to the wake window, so
  an alarm before 05:00 still gets the ramp). Through `presence_on`, the sleep-mode arm is reached
  only in the 00:00–05:00 case with no sleep mode. It still protects the B2-hold nightlight and any
  other direct caller.
- **The morning wake ramp is the next exception** (*Morning wake* below). `bedroom_morning_reset`
  calls this dispatcher too, so no ramp math is duplicated.
- **The default takes its color from AL.** The nightlight sets its own amber and the wake ramp a
  fixed 2200K.
- **The `ambient_lux` macro gives the default 0 lx** while the lights are above the nightlight and for
  2 min after they go off, because the FP300 then reads the lamps and not the day.
- **Helper `script.bedroom_set_natural_brightness(brightness_pct, transition)`** turns the lights on
  at that brightness in AL's current color, which pauses AL for them, so a new exception is just a
  `(condition, brightness, transition)` triple dropped above `default:`. The file has a worked example
  in a comment. The helper also arms `input_number.bedroom_light_expected_color_temp`, the color
  tracker's "auto" baseline.
- **`automation.bedroom_color_tracking`** (id `bedroom_color_track`) moves the color toward AL every
  15 min while in auto, so brightness sticks but color follows the sun.

## Bedtime and sleep

`script.bedroom_bedtime` is the shared "going to sleep" action. It turns on
`input_boolean.bedroom_sleep_mode` (a quiet fan cap) and AL's sleep switch, so a bare turn-on during
the night gets AL's sleep level.

- **It fades only lit lights.** If `light.bedroom_lights` is on, it pauses AL with
  `adaptive_lighting.set_manual_control: true` and fades to `scene.bedroom_nightlight` (amber 3%) over
  30 min. A dark room stays dark, because the watch's Bedtime mode usually fires after the Tap Dial
  has turned the lights off.
- **The fade is a per-call `transition: 1800` on `scene.turn_on`,** not baked into the scene, so only
  bedtime ramps. The B2 hold and the overnight nightlight stay instant.
- **What starts it.** `automation.bedroom_bedtime`, when
  `binary_sensor.pixel_watch_3_bedtime_mode` turns on while `person.daniel` is home, and a Tap Dial
  button-2 (Sleep) press (`bedroom_tap_dial_control`). **Charging is deliberately NOT a trigger**,
  because the operator charges in the room.
- **A B2 press fades in 20 s and ends dark** (`lights_out`; the operator asked for one press on
  2026-12-23). `script.bedroom_lights_out` waits out the fade, then sends a plain "off" through the
  mediator.
    - Only a person's choice of a light cancels the "off": a hold that lights the amber, button 1,
      the light dial, the app, a scene. An automation's write does not, so the room still ends dark
      after the repair of a bulb that rejoins Zigbee.
    - The watch's Bedtime mode starts no fade of its own during the wait. A press just after the
      watch's Bedtime mode restarts the routine, so it still ends dark.
    - The "off" carries no `user_id`, so it does not set manual-off. If Home Assistant restarts within
      the 20 s, the nightlight stays on.
- **Two settings make the fade gradual.** `reset_manual_control_on_sleep_mode_change: false` keeps the
  pause when AL's sleep switch turns on; with AL's default, the switch drops the room to 1% at once.
  The scene sets its level as `brightness`, because HA drops `brightness_pct` from a scene without an
  error.
- `take_over_control: true` plus `detect_non_ha_changes: false` keep AL from re-stomping the group
  mid-fade. The bulb does the ramp itself (one Zigbee command, ZCL caps ~6553s), so an HA or Z2M
  restart does not abort it, and only a bulb power-cycle would.
- **The fan stays temperature-responsive inside a seasonal band.** While `bedroom_sleep_mode` is on,
  `fan_target_level` applies an outdoor-temperature floor (L2 winter `< 45°F` / L3 shoulder
  `45–68°F` / L4 summer `≥ 68°F`, from `weather.forecast_home`) up to a fixed L5 ceiling. So
  the floor guarantees white noise even in a cold room. The indoor-temperature curve modulates within
  `[floor, 5]` on a hot night, and a missing outdoor reading falls back to the winter band. Tune the
  bands in `fan.jinja`.
- **As Sleep starts, a hand "off" on the fan that is more than 30 minutes old ends,** and a newer one
  holds (`docs/climate-and-air.md`).
- `bedroom_morning_reset` unwinds both `sleep_mode` and AL sleep mode before its fan and light
  re-applies.

The watch exposes `sensor.pixel_watch_3_next_alarm` (the real wake alarm) and
`notify.mobile_app_pixel_watch_3`. No automation reads a phone sensor.

## Morning wake

The wake ramp is gated on the geofence (`person.daniel == home`), not the FP300. The radar drops a
motionless sleeper, and a dog must not wake an empty bedroom.

### Dynamic morning wake

The wake ramp is driven by the real alarm on the watch, not a fixed time. Set alarms anywhere; only
morning ones wake.

- `sensor.bedroom_wake_start` (a `device_class: timestamp` template sensor in `files/templates.yaml`)
  is `sensor.pixel_watch_3_next_alarm − 15 min`. Its `availability:` passes MORNING alarms only
  (local hour 03:00–11:00), so a nap or evening alarm never arms it.
- `bedroom_morning_reset` time-triggers `at: sensor.bedroom_wake_start` (id `alarm`). Only that
  trigger runs the ramp.
- **One anchor drives every wake.** The `wake_elapsed` macro picks the latest past value of
  `sensor.bedroom_wake_start` and the `input_datetime.bedroom_last_wake` stamp.
  `bedroom_wake_ramp` drives the ramp from it, whether the alarm or the fallback started the wake.
    - The stamp carries most of an alarm's ramp, because the watch moves `next_alarm` to the next
      alarm within seconds of ringing. `bedroom_wake_ramp` writes it on its first tick with someone
      home, and clears the overnight overrides on that tick. An HA restart at the start of the wake
      therefore does not lose the ramp.
    - **A later alarm the same morning does not pause the ramp.** This is the operator's 2026-12-22
      ruling in #12958: the first ramp finishes, whatever the watch's next alarm says.
    - **An alarm inside a running ramp belongs to that wake.** `bedroom_morning_reset` still clears
      the overrides at that alarm, so lights turned off mid-ramp come back, at the running ramp's
      level. A level set by hand stays, dimmer or brighter.
    - **An alarm after the ramp starts its own ramp,** from 1%.

### The ramp's curve

The ramp spans a 45-min window from `alarm−15` to `alarm+30`, in three segments: 1% at the start,
about 3% at the alarm, 20% at `alarm+20` and 100% at `alarm+30`. It stays dim through the alarm and
the ~20 min after, then climbs steeply.

- The window closes at `alarm+30`, so the last frame is the one at `alarm+29`, at 92%.
- AL takes over from that 92% and sets its own level, which can be lower.
- `script.bedroom_apply_wake` draws each frame at a fixed 2200K, with no
  `adaptive_lighting.apply` turn-on flash. `automation.bedroom_wake_ramp` drives it every minute, with
  a 60 s transition.
- **Button 1 mid-window with the lights off resumes the ramp** from the current point. Its press runs
  `bedroom_apply_natural`, which hands the morning exception to `bedroom_apply_wake`. A button 1 hold
  does the same through `bedroom_apply_natural_gated` unless the lux gate blocks it.

### Fallback wake

`bedroom_fallback_wake` starts a wake at 05:00 on a weekday when the watch has no alarm dated today.
It stamps `input_datetime.bedroom_last_wake`, clears the overnight overrides and applies the first
frame. It starts whatever `input_boolean.bedroom_manual_off` holds and clears it, as the alarm reset
does, because a night that ended with manual-off on would otherwise get no wake (#8381). The ramp
itself honours manual-off, so a Tap Dial "off" mid-ramp stops it.

### The 09:00 end of the night

`bedroom_morning_reset` has a `fallback` trigger at 09:00 that clears the overnight overrides (sleep
mode, AL sleep, manual-off, fan-manual) on a day with no alarm.

- **It does not end a night whose wake is still to come or running** (`night_ends_without_a_wake`), so
  night mode lasts until a late alarm. Someone up before that alarm gets no automatic light until it.
  Cancelling the alarm after 09:00 ends the night at that moment, which also clears a manual-off set
  that morning.
- **Once a wake has run that day,** the fallback keeps fan-manual and does not re-apply the fan, so a
  fan setting made after the wake stays. The next wake clears it, and so does the next day's 09:00 if
  no wake ran that day.
- No fallback follows a ramp that runs past 09:00, so an "off" or a B2 press during it lasts until
  button 1 or the next wake.
- **It re-applies natural lighting in one case:** the night was still running and the lights were still
  on when it fired, so the bedtime nightlight would otherwise hold the room at amber 3% all day
  (#2509). The night counts as running while `bedroom_sleep_mode` or AL's sleep switch is on, because
  a Tap Dial B4 tap clears only the first. It also counts while the lights show the nightlight itself
  and no wake has started since (`nightlight_left_on`), because an arrival between 00:00 and 05:00
  gets the nightlight without either.
- It reads those states in a `variables:` step BEFORE `script.bedroom_clear_overrides`, because that
  script turns both off. Any other morning leaves the lights alone, so a scene set after a real wake
  is never clobbered.

### A level set by hand

A level set by hand wins over the wake light. The operator ruled on 2026-12-23 that a dimmer level
stops the wake light for that morning, as "off" does, and that a brighter one holds until the ramp
passes it. The watch's alarm is not affected.

- **What counts as a hand.** `bedroom_wake_hand_level_detect` hears each `light.turn_on` of the group
  that carries a `user_id`: the app, the dashboard, a scene. The Tap Dial's writes carry none, so its
  light dial, B2 press and B2 hold call `script.bedroom_wake_hand_level` themselves. A new control
  that writes a level from an automation has to call it too.
- **A lost Zigbee reply cannot stop the ramp.** The script records what the person asked for
  (`dims_the_wake`), never what the bulbs read. A bulb that reads too bright holds a frame back only
  in a wake where a person set a level (`wake_frame_due`).
- **Where it is recorded.** A dimmer level stamps `input_datetime.bedroom_wake_released`, so that wake
  sends no more frames and no release. Any level stamps `input_datetime.bedroom_wake_hand_level`. The
  next wake is later than both stamps, so nothing has to clear them.
- **A press on the Sleep button stops the wake light at any point of the ramp** (operator,
  2026-12-23). For the first 17 minutes the ramp is no brighter than the nightlight, so the press
  passes `stop` to `script.bedroom_wake_hand_level` rather than rely on its level. The lights end off,
  as on an evening press, and the watch's alarm still rings. A hold has no `stop`.
- **Dimmed to nothing is "off".** A light dial turned down to 0% in the wake window sets manual-off.
- **To get the wake light back,** press or hold button 1.

### After the wake

- **A room left during the wake goes dark 30 min after it.** `bedroom_absence_off` fires once, 5 min
  after the FP300 reads empty, and the wake window blocks it. So `bedroom_wake_ramp` turns the lights
  off from 30 min after the window, once the FP300 has read empty for 5 min (`wake_absence_due`).
    - The operator chose 30 min on 2026-12-23, because the FP300 can lose someone who dozes on. It
      acts once: lights that such a person asks for afterwards stay on.
    - The check reads the saved wake anchor, so a restart inside the 30 min, or across their end, does
      not lose it.
    - `bedroom_absence_off` applies once the window ends, and it can come first. Its 5 min start when
      the FP300 begins to read empty, so a person who leaves in the ramp's last 5 min, or later, gets
      a dark room 5 min after that reading. So does an empty room when Home Assistant restarts after
      the ramp.
- **Each wake goes back to Adaptive Lighting once.** At the end of the ramp, `bedroom_wake_ramp`
  releases AL's manual control, stamps `input_datetime.bedroom_wake_released` and saves the stamp to
  disk, because a kill would otherwise bring the old one back. The `wake_release_due` macro compares
  that stamp with the wake anchor, so a light dimmed by hand after the release keeps its level. A tick
  missed at the ramp's end is made up until 45 min after it. Lit lights wait for that while manual-off
  is on or nobody is home. Lights that are off are stamped as released at once, so lights turned back
  on later in the morning keep the level they were given.
- **The wake window counts either wake.** `binary_sensor.bedroom_in_wake_window` is on for the 45 min
  after the wake anchor. `bedroom_auto_light_allowed`, `bedroom_absence_off` and
  `bedroom_color_track` read the sensor, so a fallback morning does not let absence-off cut the ramp
  (#8383). `bedroom_apply_natural` calls `wake_elapsed` inline instead, because the sensor turns on
  only at its minute refresh and the alarm reset clears sleep mode at the alarm second.

## Zigbee device settings

The intended settings of the bedroom's Zigbee devices, and how to restore them after a re-pair, are
in *[Zigbee device settings](zigbee-device-settings.md)*.
