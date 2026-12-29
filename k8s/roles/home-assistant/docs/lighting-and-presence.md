# home-assistant — lighting and presence

Split out of the role's `CLAUDE.md` on 2026-08-15; the content is unchanged.
Presence detection, the adaptive-lighting stack, the single-guarded-writer mediator,
and the bedtime/wake routines that drive them.

## The Tap Dial
- **The button map.** A Hue Tap Dial (RDM002) drives the `light.bedroom_lights` group and the
  tower fan. The dial steps the fan ±1 level by default; inside the light-dial window it adjusts
  brightness ±12%.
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
    hold stops the fan — engages fan-manual and sets `bedroom_fan_set` off.
  - **B4 (Fan):** a press sets auto — clears fan-manual, calls `bedroom_apply_fan`, and closes the
    light-dial window. A hold opens or closes the light-dial window (`timer.bedroom_light_dial`).

  Manual taps are ungated by design — the lux gate lives on the presence path and the reset hold
  (see *The lux gate* below).
- **Tap Dial gotchas (RDM002, verified live).** Match button actions on the
  `*_press_release`/`*_hold_release` events, not `*_press`/`*_hold`: a tap fires `button_N_press`
  → `button_N_press_release`, but a HOLD fires `button_N_press` (!) then repeats `button_N_hold`
  then `button_N_hold_release`. Matching `*_press`/`*_hold` double-fires the tap before every hold
  and runs holds roughly 3×; the release events are mutually exclusive, exactly one per gesture.

  The LIGHT button (B1) calls `script.bedroom_exit_sleep` first, clearing `sleep_mode` and AL
  sleep mode. Inside the wake window it also resumes a stopped wake light. Using the normal lights
  releases the night state — the daytime sleep-exit the morning reset otherwise owns — closing the
  "very red" trap where a stuck `sleep_mode` made B1's `apply_natural` serve the amber nightlight. B2 is the Sleep button and deliberately does NOT
  exit sleep — that's the point of it.

  The FAN button (B4) is **fan-only**: it clears the `sleep_mode` flag (un-caps `apply_fan` from
  its L2 sleep cap) but does not touch AL sleep or the lights. Two reasons it stays off the
  lights: clearing AL sleep makes AL self-on the lights asynchronously (a flash that beat a prompt
  `light.turn_off`), and the FP300 illuminance is dominated by the bedroom lights themselves
  (~640 lux on / ~48 off) — anything that turns the lights off makes the in-room sensor read
  "dark" and `presence_on` re-lights them, a feedback loop the fan button must not get tangled in
  (see *The lux gate* below).
- **The dial drives the fan unless the light-dial window is open (since 2026-12-05).** The
  operator turns the dial mostly for the fan. Each turn steps the fan ±1 level through
  `script.bedroom_fan_nudge`. A B4 HOLD opens `timer.bedroom_light_dial`, a 5-min sliding window.
  While the window is `active`, the dial steps the lights instead, and each turn restarts the
  window. A right turn while the lights are off lights them through
  `script.bedroom_set_natural_brightness` at the step's brightness. That script sets Adaptive
  Lighting's colour and arms the colour tracker. A bare brightness step would light an
  unchosen colour, and `bedroom_color_track` would read it as manual and stop tracking.
  The dial goes back to the fan on expiry, on a second B4 hold, or on a B4 tap. The
  timer's `active` state IS the window — there is no `input_boolean`, so the window is closed
  after any HA restart, deliberately sidestepping the stale-override-restore trap below.
- **The fan step reads an accumulator, re-seeded after a quiet spell.** The nudge drives off the
  `input_number.bedroom_fan_expected_level` accumulator, not the laggy DREO cloud percentage, so
  rapid turns accumulate. An app or remote change sets fan-manual but leaves the
  accumulator stale. So the first turn after 30 s without a nudge re-seeds it from the live fan
  level; 30 s outlasts the ~6 s DREO ack, so a burst never re-seeds from its own echo. A turn
  engages `bedroom_fan_manual` and ignores the night/sleep caps — you are in control until a B4
  tap, a wake, or a 09:00 reset on a day with no wake clears the override. That includes a bump of
  the dial in bed at night.
  `fan_nudge_level` clamp math is a tested macro.
- **Stale override restore after an unclean shutdown.** HA then restores a STALE
  `input_boolean` snapshot, so a node power-off can resurrect an overnight override until the
  09:00/alarm morning reset clears it.
- The dial emits `dial_rotate_<dir>_<slow|fast|step>` (caught by the substring match) alongside
  `brightness_step_*`, and each button emits `button_N_press` and `button_N_hold` before its
  `_release`. No branch handles those, and `bedroom_tap_dial_control`'s condition drops them before
  they take one of its 10 queue slots. Each fan step starts `script.bedroom_fan_nudge` with
  `script.turn_on` rather than waiting on it, because the nudge blocks on the DREO cloud ack; the
  nudge's own queue (`max: 30`) holds the burst in order. That queue can still be draining when a
  button runs, so the B1 hold, B3 hold and B4 tap branches stop `script.bedroom_fan_nudge` (clearing
  its queue) before they set the fan; otherwise the queued steps would undo them.

## The lux gate
- Presence (FP300), an `input_boolean` manual-off override, and an alarm-driven morning reset
  live in the same automations file; `bedroom_presence_on` and the morning reset both call
  `script.bedroom_apply_natural`.
- **The gate definition.** The lux gate is window-aware: `in morning window OR T1 illuminance <
  90` — it waves through regardless of ambient light during the 45-min wake window, then gates on
  darkness afterward. It lives in ONE place, `binary_sensor.bedroom_auto_light_allowed`
  (templates.yaml); `bedroom_presence_on`'s darkness condition and
  `bedroom_apply_natural_gated` both reference that sensor, so the 90-lux threshold gets tuned
  there, once. The window is `binary_sensor.bedroom_in_wake_window`, which counts the real alarm
  and the 05:00 fallback wake alike (see *Manual override, bedtime and wake* below).
- **Why the gate moved off the FP300.** See *Aqara T1 ambient light sensor* below for the
  2026-09-01 move to `sensor.aqara_t1_illuminance` and the install-day measurements. An earlier
  estimate of the same bulb-dominance effect, used for the Tap Dial B4 rationale above, put the
  FP300 swing at ~640 lux on / ~48 off — a different measurement session, same conclusion: the T1
  moves only ~30 lux across a light switch, so the circularity that used to feed `presence_on` is
  now small rather than dominant. *Picking the 90-lux threshold* below covers the tuning
  constraints, the sample size, and why 90 is a first cut; *`auto_light_allowed` takes a
  `dark_fallback` argument* below covers the FP300 lag and the T1's `unknown` behavior after a
  restart.

## Presence, adaptive lighting and the mediator
- **A bright room stays off, and only a button gets an answer.** Someone who walks into a room at or
  above the lux gate gets no light and no flash (operator, 2026-12-25). The Tap Dial button-1 HOLD
  still flashes. The "reset to auto" branch in `bedroom_tap_dial_control` calls `script.bedroom_blip`
  (off -> 15% warm 2700K ~1s -> off) when its lux-gated apply (`script.bedroom_apply_natural_gated`)
  leaves the lights off: `bedroom_auto_light_allowed` == off (too bright), the sun is up, and the
  lights were already off before the reset. `was_off` is a snapshot taken before the apply, so a reset
  that turns a lit light off does not flash as well. `bedroom_blip` is the inverse of
  `bedroom_alert_pulse`: it needs no `scene.create` snapshot, because it only runs with the lights
  already off, and a plain `turn_off` restores the known state.
  **Sun-aware HOLD reset (since 2026-06-21).** `script.bedroom_apply_natural_gated` now lights when the
  lux gate allows **OR `sun.sun` is `below_horizon`** (no longer lux-only). Root cause it fixes: the FP300
  illuminance LAGS ~100 s after the bulbs switch off (sleepy `light_sampling: low` sensor — see the
  feedback-loop caveat above), so right after a manual off the gate read "bright" and the HOLD reset
  just blipped; you had to HOLD a SECOND time once the sensor caught up (confirmed live via history:
  illuminance held 553 for ~100 s, lights came on only once it dropped < 50). At night a stale-bright
  reading is physically impossible, so sun-below-horizon makes one HOLD light reliably; by day live lux
  still rules (bright room stays off). Scoped to the HOLD path ONLY — the automatic `presence_on` gate is
  unchanged — and the HOLD blip condition above carries the EXACT complement (`... and sun above_horizon`)
  so the reset can't both light and blip. A `light_sampling: high` write to shrink the lag was attempted
  but did NOT land (sleepy-device downlink not accepted — the FP300 kept reporting `low`); the sun term is
  the deterministic, git-managed fix and doesn't depend on it.
  **Verification gotcha:** an automation's `entity_id` derives from its `alias` (slugified) at
  first creation, NOT its `id` — so `bedroom_fan_temperature` (id) is
  `automation.bedroom_fan_temperature_control` (alias) in the state machine / recorder DB. Query by
  the alias-slug, not the id, when checking whether an automation loaded.
  **FP300 presence tuning (2026-06-18, "lights off while sitting at the desk" fix):** the FP300 was
  dropping `presence` ~2 min while the operator sat still (187 flips/24h, 16 false-absences 1–5 min
  that crossed `bedroom_absence_off`'s 1-min timeout). Fixed via Z2M **device settings** (NOT
  templated — set with `mosquitto_pub -t 'zigbee2mqtt/Aqara FP300/set' -m '{...}'`; re-apply after a
  re-pair): `presence_detection_options: mmwave` (radar-only — holds a stationary person; PIR sees
  only motion), `motion_sensitivity: high`, `absence_delay_timer: 60` (sec; was 10, range 10–300 —
  the hold-vs-prompt knob). `bedroom_absence_off` was bumped to **5 min** (`for: 00:05:00`) for
  FP300 false-absence de-flap (was 1 min; the Z2M device-tuning alone wasn't enough to eliminate
  brief drops on a stationary person).
  **FP300 fan false-HOLD (2026-06-18, the mirror-image fix):** the above hold-harder tuning
  over-corrected — the high-sensitivity mmwave radar read the **running tower fan's** moving air as a
  permanent occupant, so `presence` stuck `true` in an empty room (15+ min observed) and
  `bedroom_absence_off` never fired → lights stayed on. Confirmed by experiment: fan OFF → `presence`
  cleared to `false` 72s later (= the 60s `absence_delay_timer`). **No FP300 setting fixes this,
  and the operator accepted it.** Aqara's interference filter
  (`ai_interference_source_selfidentification: ON`) had no effect, and no sensitivity setting
  separates the running fan from a person. The dog also holds `presence`, because the mmwave radar
  reads a pet as an occupant. The consequence is that the bedroom lights stay on while someone is
  home but out of the room with the fan running or the dog inside. Do not retune the FP300 to
  chase it. The wake ramp is gated on `person.daniel`, not the FP300, so it is unaffected.
  **Changing `motion_sensitivity` causes a ~26 s false `presence: false` blip.** The blip can
  switch the lights off once while you tune.
- **Adaptive Lighting is a Marketplace dependency (since 2026-06-18).** `configuration.yaml` declares
  `adaptive_lighting:` for the bedroom group; the integration code installs via Marketplace into
  `custom_components/adaptive_lighting/` (on the config PVC, not templated — like `dreo`). Install it
  via Marketplace BEFORE deploying, or HA logs "integration not found" and skips the block. The deploy's
  full restart loads a newly added custom component (a YAML "Quick Reload" does not).
- **AL takes the lights only from a bare turn-on or a wake release.**
  `adapt_only_on_bare_turn_on: true` makes a turn-on that names a brightness or a color keep it, and
  marks the bulbs manually controlled. AL then leaves them alone until they turn off or the wake
  ramp releases them. Without the option, AL replaces both values on every turn-on from off.
  - **A script or a scene names both brightness and color.** Naming one pauses AL for both, so the
    bulb keeps its last value for the other. A 50% set in the app from off therefore comes on at 50%
    in the last color.
  - **A bare turn-on gets AL's level.** A plain "on" from the app or the dashboard
    gives about 100% by day and 1% while AL's sleep switch is on.
  - **`bedroom_color_track` writes only while AL is paused for color.** It reads
    `manual_control_color`, because its own write would pause an AL that is driving the lights.
  - **`bedroom_color_track` sends only when the color has moved.** It looks every 15 min and writes
    when AL's color is 50 K or more from what some bulb shows (`color_step_due`), so it sends nothing
    after sunset or around midday (operator, 2026-12-25: every write is a radio command).
    Each write fades over 890 s, so the color is at most one 15-minute step behind the sun. A bulb
    that `bedroom_bulb_check` finds behind the others gets the next one.
  - **After a hand dim, AL is paused for color too.** The color then stays where it was until the
    lights turn off, unless a script had set it.
  - **The red alert flash keeps the lights' owner.** The flash and the restore pause AL.
    `script.bedroom_alert_pulse` reads both pause lists first, and gives lights that are still on their
    old setting 1 s after the restore.
  - **AL drives `light.bedroom_bulbs` as one light.** AL takes only a light with an `entity_id`
    attribute for a group, and `expand_light_groups: false` stops it from opening one. AL sees a
    command only when it names a light on its own list, and no command names a bulb.
- **Lights keep their owner through an HA restart (`bedroom_al_pause_persist`).** AL keeps its pause
  list in memory only, and adapts every lit bulb as it loads.
  - **The record.** `input_text.bedroom_al_paused_bulbs` holds `light.bedroom_bulbs` while AL is paused. The
    automation calls `homeassistant.save_persistent_states` after each change, because HA otherwise
    saves helpers every 15 min and the pod never stops cleanly.
  - **The load.** AL loads with `only_once: true`, so it adapts nothing by itself. The automation
    waits up to 60 s for Zigbee2MQTT to report the lights. It pauses AL again when the record says so
    and the lights are not off, and sets `only_once: false`. AL adapts lights it owns at that moment. A reload of the
    AL integration alone takes the same path.
  - **What it does not restore.** The record does not say which of brightness and color was paused,
    so a bulb that was paused for one comes back paused for both.
- **One radio message reaches all three bulbs.** The only member of `light.bedroom_lights` is
  `light.bedroom_bulbs`, Zigbee2MQTT's group `Bedroom Bulbs`, so every script, the app and Adaptive
  Lighting send one command for the three. The level, the color and the transition are those a bulb
  would have been sent.
  - **No bulb answers.** Zigbee2MQTT shows all three as changed once the message is out, so a bulb that
    missed it looks right in HA until something asks it. `bedroom_bulb_check` asks twice an hour, and
    `bedroom_lights_off_retry` asks after each "off".
  - **After a bulb answers, the group copies it.** `light.bedroom_lights` then shows that bulb's level
    and color, not the mean of the three. It reads `off` only when all three do.
  - **Its bulbs are in its `group_entities` attribute.** Home Assistant's own group,
    `light.bedroom_lights`, lists its member in `entity_id` instead, and `expand()` opens only that kind.
    A template that needs the bulbs reads `state_attr('light.bedroom_bulbs', 'group_entities')`.
  - **The group lives in Zigbee2MQTT, not in git.** `k8s/roles/zigbee2mqtt/CLAUDE.md` has how to make it
    again. Without it, `light.bedroom_lights` is unavailable and no automation lights the room.
- **An "off" is sent again (`bedroom_lights_off_retry`).** A bulb that missed the "off" stays lit while
  HA reads all three off.
  - **What it does.** 10 s after the group is turned off, it sends "off" once more whatever HA shows,
    and asks each bulb for its state. While one answers `on`, it repeats every 10 s, for up to 2 min.
  - **What starts it.** A `light.turn_off` call that names `light.bedroom_lights`. The mediator, the
    blip, the Tap Dial, the app and the dashboard all send one, so a new caller needs no change. An
    "off" sent to an area, or a `light.toggle`, does not start it.
  - **What stops it.** Any `light.turn_on` of the group or of a bulb.
  - **It sets manual-off when Zigbee2MQTT could not send a person's "off".** `bedroom_manual_light_detect`
    needs a `user_id`, and the resend carries none.
  - **`bedroom_color_track` does not write while the FP300 reads `off`,** so a bulb that is still
    falsely `on` after the last retry is not relit in an empty room.
  - **An arrival still lights the room.** When the reply stays lost past the retries, the group reads
    `on` in a dark room. The `lights_lit` macro does not believe an `on` above 10% that has not changed
    for 3 min while the FP300 reads under 1 lx.
- **Light/fan mediator — single guarded writer (Phase 2, since 2026-06-22).** AUTO/programmatic
  writes of `light.bedroom_lights` go through `script.bedroom_lights_set(reason)` and of
  `fan.tower_fan` through `script.bedroom_fan_set(reason)`. The light gate is the tested
  `light_decision(reason, …)` macro in `lighting.jinja`: `presence` is GATED (manual_off/sleep/home/
  presence/lux/light-off — the conditions that used to live on `bedroom_presence_on`); `wake` yields to a
  level set by hand (*A level set by hand wins over the wake light* below); `natural`/`off` are
  pass-through (the caller pre-gates). The mediator DELEGATES to the existing
  primitives (`apply_natural`/`apply_wake`/`light.turn_off`) — it does not reimplement them.
  `bedroom_fan_set` is `auto`→`apply_fan` / `off`→arms `expected_level=0`, then `fan.turn_off`. **The manual Tap Dial is a DECLARED EXEMPTION** (writes directly, by design —
  intentional/ungated, and its brightness dial is a latency-sensitive relative step), as are
  `apply_natural_gated`, `bedroom_blip`, `bedroom_alert_pulse`, `bedroom_color_tracking`,
  `bedroom_bulb_rejoin_sync`, `bedroom_lights_off_retry`, and `bedroom_fan_startup_reconcile`. The allowed writer set is enforced **HARD** by the
  `validate-ha-config` hook via `state/sanctioned_writers.yml` (module ∪ exemptions): a new automation
  that writes an actuator directly fails CI. **Add a writer = route it through the mediator, or
  declare it in `sanctioned_writers.yml`.** `reason: "off"` MUST stay quoted (unquoted `off` is YAML
  `false` → silent no-op). It shipped in commit `d87841da7`.
  The mediator's `reason` is contract-checked by `validate-ha-config` (`mediator_reason_errors`
  in `ha_state_model.py`): every `bedroom_lights_set`/`bedroom_fan_set` call must pass a quoted
  `reason` from the declared vocabulary (`MEDIATOR_REASONS`) — a missing/typo'd reason or the
  unquoted-`off`→YAML-`false` no-op fails CI. Add a new reason to `MEDIATOR_REASONS` when you add
  one to the mediator.
- **The bulbs are asked what they really show twice an hour (`bedroom_bulb_check`).** Home Assistant
  shows what Zigbee2MQTT last assumed of a bulb, so a bulb that missed a command can look right. The
  check reads all three while the lights are on and writes one log line, and it changes no light.
  `k8s/roles/zigbee2mqtt/docs/zigbee2mqtt-bulb-routes.md` counts the lines.
- **A bulb that rejoins Zigbee copies the bulbs that stayed (`bedroom_bulb_rejoin_sync`).** A bulb
  misses every command sent while it is off the mesh, and `light.bedroom_lights` shows no mismatch,
  because the group ignores an unavailable member. When one bulb comes back, the automation waits
  5 s, then writes the other bulbs' state, brightness and color to that bulb only. It retries for up
  to about 35 s until the bulb matches.
  - **It reads the peers back first.** HA shows a peer as the last group command left it, whether or not
    the peer obeyed. Before the copy, the automation publishes a `get` to
    `zigbee2mqtt/<ieee>/get` for each peer and waits 3 s for the bulbs' own reports. On 2026-12-18
    the peers read `off` in HA while lit, and the sync turned the returning bulb off. A peer whose
    read-back is also lost still holds its stale state.
  - **When it does nothing.** No other bulb is reachable, the reachable ones disagree, or none of
    them had held its state for 30 s. The 30 s rule covers a Zigbee2MQTT restart: on 2026-12-16 all
    three bulbs returned within about 5 s. Its cost is that a bulb returning within 30 s of a light
    change is not repaired.
  - **During a fade or a scene.** Zigbee2MQTT reports a command's end state at once, so the bulb goes
    straight to where its peers are heading. Each retry reads the peers again, so a later command
    wins.
  - **Home Assistant restart.** A bulb still away when HA starts is repaired on its return, through
    `unknown`. A bulb that returns while HA is down is not repaired.
  - **Other automations.** `bedroom_presence_on` does nothing while
    a stale bulb holds the group `on`, so an arrival in the seconds before the sync turns that bulb
    off leaves the room dark. `bedroom_absence_off` writes the group, and the sync then copies `off`.
  - **Adaptive Lighting.** AL drives the group, so a write to one bulb does not pause it.
- **`files/scripts/lighting.yaml` — the "natural lighting state" dispatcher (shipped verbatim, like
  automations/scenes; wired via `script: !include_dir_merge_named scripts/`; an edit rolls the pod).**
  `script.bedroom_apply_natural` sets the bedroom group to what it would be with no manual
  intervention RIGHT NOW: an ordered `choose:` of time-based **exceptions** (brightness overrides
  on AL's natural color) with **AL color + ambient-fill brightness (`natural_brightness(hour,
  illuminance)` macro) as `default:`**. The `ambient_lux` macro gives it 0 lx while the lights are above
  the nightlight and for 2 min after they go off, because the FP300 then reads the lamps and not the day. AL is a color source at turn-on;
  `automation.bedroom_color_tracking` (id `bedroom_color_track`) moves the color toward AL every
  15 min while in auto, so brightness sticks but color follows the sun.
  The FIRST exception is the night-time dim nightlight (`scene.bedroom_nightlight`) when
  `bedroom_sleep_mode` is on OR it's 00:00–05:00 — so a presence re-trigger doesn't blast
  you (it wins over the wake ramp; at wake time sleep_mode is cleared and hour≥5, so it's false).
  **Note (since 2026-06-20):** while `sleep_mode` is on, `bedroom_presence_on` is GATED OFF entirely
  (see its conditions), so there is NO automatic "got up overnight" nightlight — getting up leaves
  the room dark and a B2 hold brings the nightlight back. The sleep-mode arm of this exception is thus
  reached via `presence_on` only in the 00:00–05:00 *no-sleep-mode* case (up late, not yet in bed);
  it still protects the B2-hold nightlight and any other direct caller of the dispatcher.
  The morning wake ramp is the next exception. It spans a **45-min window** (`alarm−15` →
  `alarm+30`, so the alarm sits 1/3 in — NOT centered), with a gentle-then-steep three-segment curve:
  1% at window start → ~3% at the alarm → 20% at `alarm+20` (the knee) → **100% at `alarm+30`**.
  The window closes at `alarm+30`, so the last frame is the one at `alarm+29`, at 92%.
  The curve deliberately STAYS DIM through the alarm and the ~20 min after (a soft, non-jarring
  wake), then does the steep climb in the final 10 min (reshaped 2026-07-05 after "too bright at the
  alarm" — the old curve hit ~12%/40% earlier and reached 40% by `alarm+15`). Aiming the curve at
  100% by window end is still deliberate (since 2026-06-29): the old pre-100% curve stopped at 40%
  then `bedroom_wake_ramp`'s hand-off to Adaptive Lighting popped the room to its full daytime
  target all at once. AL takes over from that 92% and sets its own level, which can be lower: on
  2026-12-21 it took the Lamp from 234 to 203 of 255. `sensor.bedroom_wake_start` = alarm−15 min (the window open edge;
  dynamic — see the dynamic-wake bullet below). Delegated entirely to `script.bedroom_apply_wake`
  (fixed warm 2200K, no `adaptive_lighting.apply` turn-on flash), driven per-minute by
  `automation.bedroom_wake_ramp`. Pressing button 1 mid-window with the lights off resumes the
  ramp from the current point: its press runs `bedroom_apply_natural`, which hands the morning
  exception to `bedroom_apply_wake`, and that script recomputes the right frame for now(). Holding
  button 1 does the same through `bedroom_apply_natural_gated` unless the lux gate blocks it.
  With no wake running this exception is false and the default applies. `wake_transition` macro is gone — transition is
  now always 60 s (one ramp step). **`bedroom_morning_reset` also calls this dispatcher** (single
  source of truth — no duplicated ramp math). Color temp ALWAYS comes from AL; exceptions override
  brightness only (except the wake exception, which uses fixed 2200K).
  Helper `script.bedroom_set_natural_brightness(brightness_pct, transition)` holds the AL
  release + color-apply boilerplate so a new exception is just a `(condition, brightness,
  transition)` triple dropped above `default:` — see the worked example comment in the file. It
  also arms `input_number.bedroom_light_expected_color_temp` (the color tracker's "auto" baseline)
  so `automation.bedroom_color_tracking` (id `bedroom_color_track`) knows what color it last set
  and can drift from there without treating it as a manual override.

- **Aqara T1 ambient light sensor (added 2026-08-31), `sensor.aqara_t1_illuminance`.** A dedicated
  illuminance sensor mounted near the desk, clear of the bedroom bulbs' cones, to give the room a
  reading the lights cannot contaminate — the defect the FP300 feedback-loop caveat above describes.
  **The lux gate runs on it as of 2026-09-01, at `< 90` lux** — see *Picking the 90-lux threshold*
  below. This entry records the hardware and the install-day measurements.
  Measured live on install day with the sensor stationary: switching `light.bedroom_lights` moved the
  T1 by 17-30 lx (49 dark ↔ 79 lit) while it moved the FP300 by ~550 lx (9 dark ↔ 561 lit) — a 23:1
  reduction in bulb bleed. True ambient with both the bulbs and the desk lamp off read 57 lx at 08:11
  local. The presence-triggered desk lamp beside it was measured and is NOT a contaminant: switching it
  off did not lower the reading (49 → 57 over six minutes, morning daylight rising). That mattered
  because the lamp fires on presence, so a contribution there would have biased the gate at exactly the
  moment it is evaluated — the FP300's failure mode with occupancy as the trigger instead of the bulbs.
  Daylight drift over the same window bounds the magnitude rather than pinning it, so the claim is "not
  a dominant source", not "exactly zero".
- **Picking the 90-lux threshold (2026-09-01).** The gate moved from `sensor.aqara_fp300_illuminance < 75`
  to `sensor.aqara_t1_illuminance < 90`, in `auto_light_allowed` (lighting.jinja), the
  `bedroom_auto_light_allowed` template sensor, and `bedroom_presence_on`'s dusk trigger.
  **The method matters more than the number, because the obvious method is wrong.** Scoring candidate
  thresholds by how well they agree with the OLD gate reproduces the defect: `FP300 >= 75` is mostly
  "the lights are on", not "the room is bright", so agreement with it rewards bulb contamination. Scored
  that way, agreement peaked at 40 lux and fell monotonically upward — an artifact of the contaminated
  reference, not a calibration.
  The uncontaminated method is to pair the T1 series against `light.bedroom_lights` history and keep only
  the samples taken while the lights were OFF. Over 2026-08-31 13:01 UTC to 2026-09-01 12:09 UTC that
  left **43 of 278** samples. On that subset, evening and night ambient read 1-33 lux (hours 15, 18, 01
  local) while midday read 134-264 (hours 10-11), leaving a wide empty gap. 90 sits in that gap, and
  clears the 49-79 bulb-bleed band the entry above requires.
  **The number is a first cut and the sample is thin** — 23 h, one weather pattern, and only one
  lights-off night sample. Expect to retune it once the sensor has a few days of recorder history;
  re-run the same lights-off filter rather than eyeballing the raw distribution.
- **One FP300 consumer was deliberately left alone**, because it is on the FP300's scale and
  resyncing it to 90 would be wrong. `natural_brightness` (lighting.jinja) dims the auto-on brightness
  across `lux / 75` — moving it to the T1 needs its slopes recalculated, a separate change.
- **`auto_light_allowed` takes a `dark_fallback` argument (added with the swap).** The T1 reports only on
  change, so it parks at `unknown` after an HA restart or a Z2M rename. The macro's old
  `| float(9999)` treated that as "bright" and shut the gate, which on the FP300 was harmless (it stays
  alive on temp/humidity/PIR traffic) but on the T1 would silently disable auto-lighting for a whole
  night in a stable dark room. The caller now passes `is_state('sun.sun', 'below_horizon')`, the same
  deterministic fallback `script.bedroom_apply_natural_gated` already uses for a stale read.
- **The T1 shrinks the circularity, it does not remove it.** The FP300 swings 13× across a light switch
  (48 ↔ 640); the T1 swings 1.6× (49 ↔ 79). So a gate threshold moved onto the T1 must sit clearly
  ABOVE 79 or clearly BELOW 49, never between — a value inside that band reintroduces the same
  self-referential gate in miniature. Real daylight runs into the hundreds, so a threshold picked from
  the sensor's own recorder history lands well above 79 — the 90 in force does. **Pick it from data, not
  by scaling the old 75** — that number was chosen against a lights-contaminated scale and means nothing
  on this sensor. The two constraints are independent: clearing the band is necessary but not
  sufficient, and *Picking the 90-lux threshold* above covers the part the band rule does not.
- **Z2M runtime state on the T1 (NOT in git — a re-pair wipes it).** `detection_period: 5` s, the
  factory default, left as-is: it is already the fast end and reports landed 2-9 s after a light
  switch. It is also the aggressive end for the CR2450, so watch the battery:
  `binary_sensor.bedroom_t1_battery_low` alerts through the threshold engine at 25%. The T1 is
  not in `bedroom_sensor_offline_alert`, because it reports only on change and would trip Z2M's
  passive availability timeout in a stable room. Re-apply after any re-pair
  with `zigbee2mqtt/Aqara T1/set` — see the `z2m-device-setting` skill.
- **The T1's HA entity parks at `unknown` after a Z2M rename or an HA restart**, because a rename
  republishes the MQTT-discovery configs and clears the state while the sensor only reports on change.
  Observed for 3.5 min on install day, cleared by the next brightness change. Anything that consumes
  this sensor must tolerate `unknown` — in a stable room that is a normal steady state, not a fault.
  `probe.py ha verify-entities` never reads state values, so an `unavailable` or `unknown` entity
  counts as present while its integration provides it. An entity Home Assistant only restored
  (`restored: true` in its attributes) counts as gone, and that covers every MQTT entity until the
  broker answers after a restart.

## Manual override, bedtime and wake
- **Manual light detect (since 2026-06-21).** `automation.bedroom_manual_light_detect` makes an
  app or dashboard turn-off of `light.bedroom_lights` engage `input_boolean.bedroom_manual_off`
  (and a manual turn-on clear it) — the SAME override the Tap Dial's power button sets. Without it, an
  external "off" was re-lit ~30s later by `bedroom_presence_on`'s dusk-lux trigger: the bulbs going
  dark drop the FP300 illuminance below the gate (the documented lights-dominate-illuminance feedback
  loop), and only the Tap Dial — not the dashboard tile / the app — had been
  engaging manual-off. Confirmed live via the logbook (an off by voice →
  `presence_on` numeric-state relight 36s later). It counts a change as manual only when
  **`context.user_id is not none`**. The dashboard and the
  companion app set a `user_id`; none of the automations do. `parent_id is none` cannot tell the
  two apart: an automation started by an MQTT, time or time_pattern trigger runs in a root
  context, so every Tap Dial and wake-ramp write also has no `parent_id` (#8384). The known miss is a light change made outside HA
  (the Z2M frontend, a direct Zigbee bind), which carries no `user_id`; no such bind exists.
  `bedroom_fan_manual_detect` keeps its `parent_id` test, because the DREO RF remote has no
  `user_id` and its expected-level check covers the self-echo. A `from_state` unavailable/unknown
  guard stops an HA-restart group recompute from clearing the override. Symmetric with button 1
  (off→engage, on→clear).
- **Bedtime / sleep routine (since 2026-06-18).** `script.bedroom_bedtime` (the shared "going to
  sleep" action) engages `input_boolean.bedroom_sleep_mode` (a quiet fan cap). Then, only if
  `light.bedroom_lights` is on, it pauses AL with `adaptive_lighting.set_manual_control: true` and
  fades to `scene.bedroom_nightlight` (amber 3%) over 30 min.
  A dark room stays dark: the watch's Bedtime mode usually fires after the Tap Dial has already
  turned the lights off, and an unconditional fade relit the room to amber. It then turns on AL's
  sleep switch, so a bare turn-on during the night gets AL's sleep level. The fade is a per-call `transition: 1800` on `scene.turn_on` (NOT baked into
  the scene), so only bedtime ramps — the B2-hold and overnight "got up" nightlight stay instant.
  (Lengthened 900 -> 1800 on 2026-06-23 — the 15-min descent felt too fast.)
  **A B2 press fades in 20 s and ends dark** (`lights_out`; the operator asked for one press on
  2026-12-23). `script.bedroom_lights_out` waits out the fade, then sends a plain "off" through the
  mediator. Only a person's choice of a light cancels the "off": a hold that lights the amber, button 1,
  the light dial, the app, a scene. An automation's write does not, so the room still ends dark after a red
  alert flash or the repair of a bulb that rejoins Zigbee. A flash that was running at the press puts the
  old level back until the "off". The watch's Bedtime mode starts no fade of its own during the wait. A press
  just after the watch's Bedtime mode restarts the routine, so it still ends dark.
  The "off" carries no `user_id`, so it does not set manual-off. If Home Assistant restarts within the
  20 s, the nightlight stays on.
  Two settings make the fade gradual. `reset_manual_control_on_sleep_mode_change: false` keeps the
  pause when AL's sleep switch turns on; with AL's default, the switch clears the pause and AL drops
  the room to 1% at once, as it did on 2026-12-20. The scene sets its level as `brightness`, because
  HA drops `brightness_pct` from a scene without an error, and the fade then changes only the color.
  `take_over_control: true` + `detect_non_ha_changes: false` keep AL from re-stomping the group
  mid-fade. The bulb does the
  brightness+color ramp internally (single Zigbee command, ZCL caps ~6553s), so an HA/Z2M restart
  mid-fade doesn't abort it — only a bulb power-cycle would. Triggered by `automation.bedroom_bedtime`
  off `binary_sensor.pixel_watch_3_bedtime_mode` → on (gated `person.daniel == home`), and off a **Tap
  Dial button-2 (Sleep) press** (`bedroom_tap_dial_control`). **Charging is deliberately
  NOT a trigger** (operator charges in-room). **Fan stays temperature-responsive, just bounded to a
  seasonal band:** when `bedroom_sleep_mode` is on, `bedroom_apply_fan`/`fan_target_level` apply an
  **outdoor-temp seasonal FLOOR** (L2 winter `< 45°F` / L3 shoulder `45–68°F` / L4 summer `≥ 68°F`,
  from `weather.forecast_home`) up to a fixed **L5 ceiling** — the floor guarantees white noise even in
  a cold room (curve wants 0 → floor holds), the indoor-temp curve modulates within `[floor, 5]` on a
  hot night, and a missing outdoor reading falls back to the winter band (quiet L2, the old behavior).
  Replaced the old flat L2 sleep cap 2026-07-13; TUNE the bands/floors/ceiling in `fan.jinja`. It does
  NOT freeze the fan. As Sleep starts, a hand "off" on the fan that is more than 30 minutes old ends, and
  a newer one holds (`docs/climate-and-air.md`). `bedroom_morning_reset` unwinds both sleep_mode + AL sleep mode before its fan/
  light re-applies (later moves to the watch-alarm wake). The watch exposes
  `sensor.pixel_watch_3_next_alarm` (the real wake alarm) + `notify.mobile_app_pixel_watch_3`;
  no automation reads a phone sensor.
- **Dynamic morning wake (since 2026-06-18).** The wake ramp is driven by the real alarm, not a
  hardcoded time. `sensor.bedroom_wake_start` (a `device_class: timestamp` template sensor in
  `files/templates.yaml`) = `sensor.pixel_watch_3_next_alarm − 15 min`, `availability:` gated to
  MORNING alarms only (local hour 03:00–11:00) so a nap/evening alarm never arms it. It anchors the
  real alarm's wake: `bedroom_morning_reset` time-triggers `at: sensor.bedroom_wake_start` (id
  `alarm`). Everything else reads it together with the `input_datetime.bedroom_last_wake` stamp,
  through `wake_elapsed` (see *One anchor drives every wake* below). `bedroom_morning_reset` also has a `fallback` trigger at 09:00 that clears the
  overnight overrides (sleep mode, AL sleep, manual-off, fan-manual) on no-alarm days; only the
  `alarm` trigger runs the ramp. Once a wake has run that day, the fallback keeps fan-manual and does
  not re-apply the fan, so a fan setting made after the wake stays. The next wake clears it, and so
  does the next day's 09:00 if no wake ran that day. **The fallback does not end a night whose wake is still to come or
  running** (`night_ends_without_a_wake`), so night mode lasts until a late alarm. Someone up before
  that alarm gets no automatic light until it. Cancelling the alarm after 09:00 ends the night at that
  moment, which also clears a manual-off set that morning. No fallback follows a ramp
  that runs past 09:00, so an "off" or a B2 press during it lasts until button 1 or the next wake.
  The fallback re-applies natural lighting in ONE case — the night was
  still running and the lights were still on when it fired, so the
  bedtime nightlight would otherwise hold the room at amber 3% all day (#2509). The night counts as
  running while `bedroom_sleep_mode` or AL's sleep switch is on: a Tap Dial B4 tap clears only the
  first. It also counts while the lights show the nightlight itself and no wake has started since
  (`nightlight_left_on`), because an arrival between 00:00 and 05:00 gets the nightlight without either. It reads the states
  in a `variables:` step BEFORE `script.bedroom_clear_overrides`, because that script is what turns
  both off. Any other morning leaves the lights alone, so a scene set after a real wake is
  never clobbered. **The wake ramp is gated on the GEOFENCE
  (`person.daniel == home`), NOT the FP300 room sensor** (changed 2026-06-19). The room presence
  sensor was the gate originally, but with `motion_sensitivity` reverted to `high` (no setting
  separates the running fan from a person — see the FP300 fan false-HOLD note) the radar drops a
  motionless sleeper, so `presence` can read `off`/`unknown` at the exact moment you need waking
  (e.g. right after an HA restart the battery Zigbee radio hasn't reported yet). `person home` is the
  reliable "you're here to be woken" signal and still won't ramp an empty bedroom while away (an FP300
  dog/false-positive can't trigger the wake either). **Uses the WATCH alarm** (`pixel_watch_3`), not the
  phone's (unreliable). Watch caveat moot now — set alarms anywhere; only morning ones wake.
- **One anchor drives every wake.** The `wake_elapsed` macro picks the anchor from
  `sensor.bedroom_wake_start` and the `input_datetime.bedroom_last_wake` stamp: the latest one that
  is past. `bedroom_wake_ramp` drives the ramp from it, whether the alarm or the fallback started the
  wake. The stamp is what carries most of an alarm's ramp, because the watch moves `next_alarm` to the
  next alarm within seconds of ringing. `bedroom_wake_ramp` writes it on its first tick with someone
  home, and clears the overnight overrides on that tick. An HA restart at the start of the wake
  therefore does not lose the ramp, even when `bedroom_morning_reset` never ran.
  - **A later alarm the same morning does not pause the ramp.** The operator ruled on 2026-12-22 that
    the first ramp finishes, whatever the watch's next alarm says.
  - **An alarm inside a running ramp belongs to that wake.** `bedroom_morning_reset` still clears the
    overrides at that alarm, so lights turned off mid-ramp come back, at the running ramp's level. A
    level set by hand stays, dimmer or brighter.
  - **An alarm after the ramp starts its own ramp,** from 1%.
- **Fallback wake.** `bedroom_fallback_wake` starts a wake at 05:00 on a weekday when the watch has no
  alarm dated today. It stamps `input_datetime.bedroom_last_wake`, clears the overnight overrides and
  applies the first frame. It starts whatever `input_boolean.bedroom_manual_off` holds and clears it,
  the same way the alarm reset does: a night that ended with manual-off on otherwise got no wake at
  all (#8381). The ramp itself honours manual-off, so a Tap Dial "off" mid-ramp stops it.
- **A level set by hand wins over the wake light.** The operator ruled on 2026-12-23 that a dimmer
  level stops the wake light for that morning, as "off" does, and that a brighter one holds until the
  ramp passes it. The watch's alarm is not affected.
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
  - **A press on the Sleep button stops the wake light at any point of the ramp.** The operator ruled
    this on 2026-12-23. For the first 17 minutes the ramp is no brighter than the nightlight, so the
    press passes `stop` to `script.bedroom_wake_hand_level` rather than rely on its level. The lights
    end off, as on an evening press, and the watch's alarm still rings. A hold has no `stop`.
  - **Dimmed to nothing is "off".** A light dial turned down to 0% in the wake window sets manual-off.
  - **To get the wake light back,** press or hold button 1.
- **A room left during the wake goes dark 30 min after it.** `bedroom_absence_off` fires once, 5 min
  after the FP300 reads empty, and the wake window blocks it. So `bedroom_wake_ramp` turns the lights
  off from 30 min after the window, once the FP300 has read empty for 5 min (`wake_absence_due`). The
  operator chose 30 min on 2026-12-23, because the FP300 can lose someone who dozes on. It acts once:
  lights that such a person asks for afterwards stay on. The check reads the saved wake anchor. A restart
  inside the 30 min, or across their end, therefore does not lose it.
  `bedroom_absence_off` still applies once the window ends, and it can come first. Its 5 min start when
  the FP300 begins to read empty, so a person who leaves in the ramp's last 5 min, or later, gets a dark
  room 5 min after that reading. So does an empty room when Home Assistant restarts after the ramp.
- **Each wake goes back to Adaptive Lighting once.** At the end of the ramp, `bedroom_wake_ramp`
  releases AL's manual control, stamps `input_datetime.bedroom_wake_released` and saves the stamp to
  disk, because a kill would otherwise bring the old one back and release the lights twice. The `wake_release_due` macro compares that stamp with the
  wake anchor, so a light dimmed by hand after the release keeps its level. A tick missed at the
  ramp's end is made up until 45 min after it. Lit lights wait for that while manual-off is on or
  nobody is home. Lights that are off are stamped as released at once, so lights turned back on
  later in the morning keep the level they were given.
- **The wake window counts either wake.** `binary_sensor.bedroom_in_wake_window` is on for the
  45 min after the wake anchor. `bedroom_auto_light_allowed`,
  `bedroom_absence_off` and `bedroom_color_track` read the sensor,
  so a fallback morning no longer lets absence-off cut the ramp (#8383).
  `bedroom_apply_natural` calls `wake_elapsed` inline instead: the sensor turns on only at its
  minute refresh, and the alarm reset clears sleep mode at the alarm second.
- **HISTORY — the wake ramp stopped reading sleep quality on 2026-08-16.** The short-night
  softening and the "you slept N h" note were removed: their only source, `sensor.pixel_9_pro_sleep_duration`, no
  longer exists on either device. The `wake_brightness` comment in `custom_templates/lighting.jinja`
  says what rebuilding it would take.

## Zigbee device settings

Zigbee2MQTT keeps each device's settings on the device and in its own data volume, not in
git, so a re-pair resets them. These tables are the intended setting set for the bedroom's
battery devices, the desk surge strip and the air purifier's plug. To restore it after a re-pair,
apply each row marked *re-apply* with
`scripts/z2m/set_device_option.sh '<device>' <key> <value>`, top to bottom, as the
`z2m-device-setting` skill describes. A row marked *skip* is not re-applied.

The values were read from the live HA entities on 2026-12-09. The *Value* column holds what
Z2M accepts on `zigbee2mqtt/<device>/set`, which is not always what HA displays: HA shows the
two AI switches as `on`/`off`, and Z2M takes `"ON"`/`"OFF"`.

Status means:

- **deliberate**: chosen for a recorded reason, given in the *Why* column.
- **untuned**: nobody chose it; it is the value as read on 2026-12-09.
- **intended**: the value the device should carry, not yet applied.
- **applied**: the value was applied and Z2M's reply confirmed it, on 2026-12-11 for the Tap Dial and
  2026-12-18 for the desk surge strip.

### Aqara FP300

The two sampling presets come first. Each `*_sampling` preset other than `custom` sets its own
period, interval and threshold, and Z2M documents those values as taking effect in `custom`
mode only. So while a preset is `low` or `high`, its dependent rows are *skip*: writing one
could switch the preset to `custom` or be ignored. Change a preset to `custom` only on
purpose, then set its dependent rows after it.

| Key | Value | Status | Action | Why |
|---|---|---|---|---|
| `presence_detection_options` | `mmwave` | deliberate | re-apply | Radar only, so a stationary person holds presence; PIR sees only motion. See *Presence, adaptive lighting and the mediator* above. |
| `motion_sensitivity` | `high` | deliberate | re-apply | The desk-sitting false-absence fix. A change causes a ~26 s false `presence: false` blip. |
| `absence_delay_timer` | `60` | deliberate | re-apply | Seconds before the device reports absence; the hold-versus-prompt trade-off. Range 1-300. |
| `ai_interference_source_selfidentification` | `"ON"` | deliberate | re-apply | Tried against the fan false-hold. It had no effect and was left on. |
| `ai_sensitivity_adaptive` | `"OFF"` | untuned | re-apply | |
| `pir_detection_interval` | `30` | untuned | re-apply | Seconds; inert while `presence_detection_options` is `mmwave`. |
| `detection_range` | `16777215` | untuned | re-apply | A 24-bit mask of 0.25 m zones; all bits set is the full 0-6 m range. The converter also reports this value when the device answers with an empty buffer, so the reading alone does not prove all zones are set. |
| `led_disabled_night` | `false` | untuned | re-apply | |
| `temp_and_humidity_sampling` | `low` | untuned | re-apply | Preset. |
| `temp_and_humidity_sampling_period` | `600` | untuned | skip | Seconds; follows the `low` preset. |
| `temp_reporting_mode` | `threshold and interval` | untuned | skip | Follows the preset. |
| `temp_reporting_interval` | `3600` | untuned | skip | Seconds; follows the preset. |
| `temp_reporting_threshold` | `1` | untuned | skip | °C; follows the preset. |
| `humidity_report_mode` | `threshold and interval` | untuned | skip | Follows the preset. |
| `humidity_reporting_interval` | `3600` | untuned | skip | Seconds; follows the preset. |
| `humidity_reporting_threshold` | `15` | untuned | skip | %; follows the preset. |
| `light_sampling` | `high` | untuned | re-apply | Preset. The lux gate reads the T1, not the FP300, so this rate drives only the FP300's own consumers. |
| `light_sampling_period` | `10` | untuned | skip | Seconds; follows the `high` preset. |
| `light_report_mode` | `threshold and interval` | untuned | skip | Follows the preset. |
| `light_reporting_interval` | `3600` | untuned | skip | Seconds; follows the preset. |
| `light_reporting_threshold` | `15` | untuned | skip | %; follows the preset. |

### Aqara T1

| Key | Value | Status | Action | Why |
|---|---|---|---|---|
| `detection_period` | `5` | deliberate | re-apply | Seconds. The factory default, kept on purpose: it is the fast end, and reports land 2-9 s after a light switch. Range 1-59. See *Z2M runtime state on the T1* above. |

### Tap Dial

The Tap Dial's one setting is a Z2M device option, not a device setting, so it goes to
`zigbee2mqtt/bridge/request/device/options` rather than `zigbee2mqtt/Tap Dial/set`. Z2M keeps
it in `devices.yaml`, so a re-pair drops it too. Apply it with
`scripts/z2m/set_device_option.sh --options 'Tap Dial' availability '{"timeout":150}'`.

| Key | Value | Status | Action | Why |
|---|---|---|---|---|
| `availability` | `{"timeout": 150}` | applied | apply with `--options` | Minutes. The dial checks in about every 124 minutes, so the global 60-minute `availability.passive.timeout` reads it offline for about an hour of each cycle. 150 clears one check-in with margin. The global value stays at 60, because `bedroom_sensor_offline_alert` relies on it to catch an FP300 dropout. |

### Air Purifier

The purifier's plug is a Third Reality 3RSP02028BZ. It takes `off`, `previous` or `on` as the state it
powers up in.

| Key | Value | Status | Action | Why |
|---|---|---|---|---|
| `power_on_behavior` | `on` | deliberate | re-apply | No automation turns the plug on, so a power cut must not leave the purifier off. |

### Desk Surge Protector Strip

The strip is a Third Reality smart plug and a Zigbee router. Its rows are Zigbee reporting
configuration, not device settings, so each goes to
`zigbee2mqtt/bridge/request/device/reporting/configure` through the script's `--reporting`
mode. The *Value* column is the object the mode takes, on endpoint 1 of the
`haElectricalMeasurement` cluster. A re-pair resets the rows, and so does a Z2M reconfigure,
which re-runs the converter's own reporting setup.

The converter's setup reports each of the three attributes at most every 5 s. On 2026-12-18
the strip sent 873 of Z2M's 1055 MQTT publishes in one hour, while the three bedroom Hue bulbs
lost their routes back to the coordinator. A 60 s minimum caps the strip at 180 reports an
hour. The throttle did not stop the bulbs' failures, which
`k8s/roles/zigbee2mqtt/docs/zigbee2mqtt-bulb-routes.md` tracks. Each `reportable_change` is the converter's
own threshold, in the raw units the device reports. No HA automation reads the strip's power,
current or voltage, so the slower reports delay nothing.

| Key | Value | Status | Action | Why |
|---|---|---|---|---|
| `haElectricalMeasurement.activePower` | `{"endpoint":1,"minimum_report_interval":60,"maximum_report_interval":3600,"reportable_change":10}` | applied | apply with `--reporting` | The 5 s minimum made the strip the busiest device on the mesh. |
| `haElectricalMeasurement.rmsCurrent` | `{"endpoint":1,"minimum_report_interval":60,"maximum_report_interval":3600,"reportable_change":50}` | applied | apply with `--reporting` | As above. |
| `haElectricalMeasurement.rmsVoltage` | `{"endpoint":1,"minimum_report_interval":60,"maximum_report_interval":3600,"reportable_change":5}` | applied | apply with `--reporting` | As above. |

To check that the strip honours the rows, count its publishes over an hour after applying them.
In the hour after they were applied, the count was 270, down from 873. That is above the 180 the
three rows allow, so the strip also reports something else often:

```bash
kubectl -n homelab logs deploy/zigbee2mqtt -c zigbee2mqtt --since=1h \
  | grep -c "topic 'zigbee2mqtt/Desk Surge Protector Strip'"
```
