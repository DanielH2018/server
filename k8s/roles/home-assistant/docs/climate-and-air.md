# home-assistant — climate, air quality and the dashboard

Fan control, the YAML dashboard and entity customization, and the outdoor-AQI window
advisor.

- **Temperature → fan control (since 2026-06-18; smoothed 2026-06-18).** `script.bedroom_apply_fan`
  (in `files/scripts/fan.yaml`) drives `fan.tower_fan` (DREO, 9 levels) from
  `sensor.bedroom_fan_control_temperature` (°F) on a **smooth ~0.8-level-per-°F curve**: off below
  ~72°F, then `ideal = (t − 71)/1.3` → `round` clamped 1–9 (72→L1 … ~82→L9). A **~0.7-level hysteresis
  deadband** (`want` only steps when temp wants ≥0.7 level away from current; turning on jumps to the
  ideal) prevents flapping. **Level caps:** max **L4** during 22:00–06:00; in sleep mode an
  outdoor-temp seasonal **floor** (L2/L3/L4) up to an **L5 ceiling** (*Bedtime and sleep* in `lighting-and-presence.md`).
  Works in fan LEVELS, not raw %, because the DREO integration `math.ceil()`s a requested % up to the
  next level — send `(L−0.5)/9·100`% to hit level L. That `%`<->level conversion (and the `9`-level
  count) lives once in the `pct_to_level`/`level_to_pct` macros in `files/custom_templates/fan.jinja`,
  shared with `bedroom_fan_manual_detect` so the round-trip can't drift. Tune the curve (the `71`
  start offset and the `1.3` divisor) in `fan_target_level` in `files/custom_templates/fan.jinja`.
  **The control temperature is the AirGradient's, or the FP300's plus 2 °F while the AirGradient is
  out** (`fan_control_temperature` in `fan.jinja`, which holds the measured offset). With neither
  reading, the script leaves the fan as it is.
  Same script-computes / caller-gates split as the lights:
  `bedroom_fan_temperature` (triggers on temp change + 22:00 + 06:00) gates on
  `input_boolean.bedroom_fan_manual` then calls the script. `bedroom_fan_manual_detect` sets that
  override on a real manual change. **`parent_id is none` alone self-trips** here — `dreo` is
  `cloud_push` and its setters only `_send_command` (no optimistic state), so our OWN command's
  value arrives via a parent-less websocket echo that looks manual. Fix: `bedroom_apply_fan` writes
  the level it's about to command to `input_number.bedroom_fan_expected_level` first, and the
  detector flags only when `parent_id is none AND (preset change OR new fan level != expected)` — so
  our echo (level == expected) is ignored, a real manual/remote change is caught. The RF remote is
  caught too (the fan reports app/panel/remote changes to the DREO cloud).
  **The Tap Dial's dial steps the fan ±1 level by default** (engaging `bedroom_fan_manual`).
  **Tap Dial button 4 = reset the fan to automatic** (clear `bedroom_fan_manual` + apply, night-cap
  aware); a wake clears it too, as does a 09:00 reset on a day with no wake, and Sleep clears it for
  an old "off" (below). **Button 3 (fan character): tap toggles oscillation
  (sweep↔fixed via `fan.oscillate` — orthogonal to speed, does not touch the override); hold
  force-stops the fan (engages `bedroom_fan_manual` first so the temp curve won't restart it, then
  `bedroom_fan_set`).** Tune the fan curve (start offset,
  slope, caps, sleep floor) in `fan_target_level` only.
  **Manual fan survives a restart (since 2026-06-21).** A hand-set fan speed used to be undone by a
  restart: an unclean shutdown can drop the `bedroom_fan_manual` +
  `bedroom_fan_expected_level` helpers when they changed within ~15 min of the restart (the
  `restore_state` dump cycle), so they restore STALE (override off, old level) and
  `bedroom_fan_temperature` re-applies the auto level on the first post-boot temp report (observed live:
  a hand-set L3 bumped to L5 after a deploy, the stale-restore trap in the "lost my change"
  direction). Two coordinated fixes: (1) `bedroom_fan_temperature` now
  skips a temp **state** trigger whose `from_state` is `unknown`/`unavailable` (the boot re-report), and
  every trigger while `bedroom_fan_startup_reconcile` runs, so the restart can't drive the fan before the
  override is rebuilt; (2) `bedroom_fan_startup_reconcile`
  (on `homeassistant` start) captures the fan's restored level FIRST (the DREO cloud keeps the physical
  speed across the restart), then once temp is known compares it to the **hysteresis-free** auto ideal
  (`fan_target_level` with `cur_level=0`) — under auto control the fan tracks within ~1 level of ideal,
  so a fan >1 level off was hand-set: it re-engages the override, re-arms `expected_level`, and
  re-asserts the level. Only when home + fan on + temp known; the `>1` tolerance means a legit auto level
  rarely trips it (the FP300 fallback can be 0.9 °F off, about 0.7 of a level). Does NOT recover a manual speed within 1 level of the auto ideal (accepted).
- **Sleep ends a hand "off" on the fan that is more than 30 minutes old** (operator ruling,
  2026-12-23), so an "off" from the afternoon does not cost the night its white noise. An "off" of 30
  minutes or less holds for the night, and so does a speed set by hand, whatever its age.
  - **When.** `script.bedroom_fan_end_old_off` clears `bedroom_fan_manual` only as Sleep starts:
    `script.bedroom_bedtime` calls it while sleep mode is still off. The watch can run the bedtime
    routine again in the night, and an "off" given during Sleep must survive that.
  - **The dashboard's Sleep mode switch only sets the flag** (operator, 2026-12-25). It does not end an
    old "off", and its fan limits apply from the next temperature reading or the next 22:00 or 06:00.
  - **A second Sleep in one night keeps the "off".** A Button 1 press ends Sleep, so a tap at 03:00
    starts it again. An "off" that Sleep kept, or that was given during Sleep, therefore holds until 2
    hours after that Sleep ends. A nap's "off" is past that by the night, so Sleep ends it. One from a nap
    that ends within 2 hours of bedtime still holds.
  - **The time.** `script.bedroom_fan_stamp_off` keeps the end of the hold in
    `input_text.bedroom_fan_off_held_until`. `bedroom_fan_off_stamp` calls it for any "off" while the
    override is on, the away shut-off of a hand-set fan included, and as Sleep ends. The B3 hold and the
    dial call it too, because a second "off" on a fan that is already off changes no state. Each stamp is
    saved at once, so it survives a restart.
  - **An unavailable fan counts as off.** Sleep judges its "off" as usual, and the first temperature
    reading after the reconnect starts it. A fan that comes back on clears the time, so a hand-set
    speed stays.
  - **No time means recent.** A hand-set fan that is switched off while Home Assistant is down has
    none, so it holds for that Sleep. A fan on automatic has no override to hold, and the temperature
    starts it again. The helper is an `input_text` because an `input_datetime` with no saved state reads
    midnight today.
- **The air purifier is always on** (operator, 2026-12-25). No automation writes `switch.air_purifier`.
  The purifier starts whenever its plug gets power, so the plug's `power_on_behavior` must be `on`, or a
  power cut can leave it off. The *Air Purifier* table in `zigbee-device-settings.md` holds that
  setting. The dashboard's **Purifier** tile still turns the plug off and on by hand, and nothing
  undoes it.
- **YAML dashboard + entity customization.** `configuration.yaml` registers a YAML
  dashboard via `lovelace: dashboards:` (NOT the legacy top-level `mode: yaml` — deprecated,
  removed in HA 2026.8) pointing at `config/ui-lovelace.yaml`
  (`files/ui-lovelace.yaml`), shown in the sidebar as "Bedroom".
  `homeassistant: customize: !include customize.yaml` holds friendly-name/icon overrides
  (`files/customize.yaml`). Both are carried verbatim by the ConfigMap, so an edit
  rolls the pod (~120s). Built-in cards only — no Lovelace `resources:`/`resource_mode:`.
  **The landing dashboard is NOT YAML-configurable:** HA opens its auto-generated areas "Overview"
  unless "Bedroom" is set as default in the UI (Settings → Dashboards → ⋮ → "Set as default for
  everyone"). Home Assistant keeps the choice in `.storage` on the config PVC. Cards: APC UPS, **AirGradient ONE air quality** (CO₂ gauge +
  pollutant glance — the metrics the threshold alerts fire on), the outdoor weather + AQI cards
  (see the outdoor-AQI bullet), DREO Tower Fan, and **Bedroom lighting + controls** — a
  `light.bedroom_lights` **`tile`** card carrying inline `light-brightness` + `light-color-temp`
  feature sliders (built-in features, no HACS; tap the tile for HA's full RGB color wheel in the
  more-info dialog — the Hue bulbs are `color_temp` + `xy`) stacked above the **Bedroom Controls**
  `entities` card (AL master switch + the three override booleans) — then the **Room sensors**
  glance (FP300 presence and temperature, T1 illuminance, the lux gate's
  `binary_sensor.bedroom_auto_light_allowed`, the window contact, the purifier switch) and a
  **Batteries** glance (FP300, Tap Dial, T1, window sensor). Illuminance is the T1's because the
  bedroom lights dominate the FP300's reading.
  **AL caveat:** Adaptive Lighting runs `take_over_control: true`, so dragging the color-temp (or
  brightness) slider pauses AL for that light until the next reset — expected, not a bug.
- **Outdoor AQI + window advisor (since 2026-06-20).** Open-Meteo's free air-quality API feeds
  four sensors: `sensor.outdoor_pm2_5` & `sensor.outdoor_pm10` (µg/m³), `sensor.outdoor_us_aqi`,
  `sensor.outdoor_ozone` — pulled via `files/rest.yaml` (copy'd, not templated; **no API key**;
  a `resource_template` reads `zone.home` lat/lon so the coordinates never enter git;
  `scan_interval: 1800` = poll every 30 min, the API being hourly). Two outdoor threshold
  `binary_sensor`s (in `files/thresholds.yaml`) wire into the existing **threshold-alert
  engine** as their own categories: `airqualityoutdoor` (`binary_sensor.outdoor_pm2_5_high`,
  `upper: 35` → alerts ≥ 40, moderate → `watch`) and `airqualityoutdoorsevere`
  (`binary_sensor.outdoor_pm2_5_severe`, `upper: 100` → alerts ≥ 105, wildfire tier →
  `watch`+`pierce`). Mirrors the indoor `airquality`/`airqualitysevere` split (one `watch`/`pierce`
  per category). The **"Open the window?"** advisor is `automation.bedroom_window_advisor`, which
  sends once per spell (next bullet). It calls
  the tested `custom_templates/ventilation.jinja` `ventilation_advice()` macro ONCE (numbers in →
  `'none'`/`'stale'`/`'cool'`): **`stale`** = indoor air stale (CO₂ or VOC high) AND outside clean
  & comfortable (55–78 °F); **`cool`** = indoor > 78 °F AND outdoor ≥ 5 °F cooler (`cool_delta`) AND
  outdoor air safe; `stale` outranks `cool`; the `choose:` no-ops on `none`. **Smoke guard (load-
  bearing):** the macro returns `none` whenever `outdoor_pm > 25` (`pm_safe`) OR
  `outdoor_pm10 > 50` (`pm10_safe`) — the two ABSOLUTE air-quality caps. There is deliberately no
  relative "outdoor dirtier than indoors" term: it kept vetoing CO₂/cooling ventilation on
  safe-but-moderate outdoor air past a HEPA-scrubbed indoor (the recurring regression, dropped
  2026-07-01 after a relative margin then a relative floor both leaked). Objectively-safe air (under
  the caps) is fine to bring in — so it can never advise ventilating into unsafe air. Notify is
  routine via `script.bedroom_notify` (`tag: window_advice`). Macro math unit-tested in
  `tests/climate/test_ventilation_macros.py`; the HA `round` returns an int at precision 0
  (`forgiving_round`), so the "N° cooler" message renders cleanly. Dashboard:
  `weather.forecast_home` card + an outdoor-AQI glance (US AQI/PM2.5/PM10/ozone) next to the
  indoor AirGradient card in `ui-lovelace.yaml`.
- **The "Open a window?" advice is sent once per spell of stale air** (operator, 2026-12-23). The
  automation's one trigger is `binary_sensor.bedroom_window_opening_would_help` (`files/templates.yaml`)
  going from off to on, and the macro `open_window_spell` decides that sensor's state. The trigger also
  takes `unknown`, which a sensor with no saved state reads for its first 90 minutes.
  - **A spell starts** when `ventilation_advice` returns `stale` or `cool`, the operator is home, sleep
    mode is off and the window does not read open. All of that must hold for 5 minutes (`delay_on`).
    A spell that starts while the operator is out or asleep sends once they are back or up.
  - **A spell ends** when the verdict is `none` for 90 minutes (`delay_off`). Going out, going to bed and
    opening the window do not end it. The outdoor reading changes about once an hour, so one reading over a
    cap does not end it either. Air that clears and goes stale again within the 90 minutes is the same spell.
  - **A missing reading keeps the sensor's state**, because `ventilation_advice` reads one as `none`.
  - **A restart sends nothing.** HA restores the sensor before it renders the template, and it arms the
    trigger after that. The CO2 and VOC inputs are the `_held` sensors, which keep their state too. An
    unclean shutdown within 15 minutes of the start of a spell can still repeat the message.
- **The "Close the window" advice sounds through Do Not Disturb only in severe air.** The operator ruled
  on 2026-12-23 that only severe air breaks through. `automation.bedroom_window_close_advisor` starts its
  smoke advice at the smoke guard's caps (PM2.5 above 25 or PM10 above 50) and sends it as a normal
  notification. It sets `pierce` only while `binary_sensor.outdoor_pm2_5_severe` is on, from PM2.5 105. It
  reads that sensor and not its `_held` twin, which turns on 30 s after the reading that sends the advice.
- **"Close the window" also covers rain and cold.** `close_window_advice` (`ventilation.jinja`) puts
  smoke before rain and rain before cold. Cold needs under 55 °F outside and under 68 °F in the room.
  While you are away, rain is sent at once (class `safety`) and cold waits for your return (class
  `comfort`).
