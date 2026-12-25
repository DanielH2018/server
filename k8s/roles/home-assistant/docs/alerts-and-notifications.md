# home-assistant — alerts and notifications

Split out of the role's `CLAUDE.md` on 2026-08-15; the content is unchanged.
The threshold-alert engine, the `bedroom_notify` routing script, and every automation
that reports rather than actuates.

- **Threshold alerts — unified engine (since 2026-06-18).** `thresholds.yaml` defines the
  built-in `threshold` binary-sensors; the platform's native hysteresis (on past bound±hyst)
  stops an alert from bouncing. All but CO2 high and VOC high feed ONE automation `bedroom_threshold_alert`
  (files/automations/alerts.yaml) in **categories** — air quality (PM2.5/NOx, `upper`),
  **air quality SEVERE** (the same 2, CO2 and VOC at a higher cutoff), battery (FP300/Tap Dial at 20%, the coin-cell
  T1 and window sensor at 30%, `lower`), humidity (high `upper` + low `lower`), temperature, outdoor
  air, and `watch`. The `watch` category alerts when `sensor.pixel_watch_3_next_alarm` has held a
  past time for over 36 h, the sign that the watch stopped reporting while its entities stay
  available; `sensor.pixel_watch_next_alarm_overdue` (templates.yaml) carries the hours and the
  36 h derivation sits at its threshold in thresholds.yaml. The category is encoded in each trigger `id` (`<cat>_bad`/`<cat>_ok`);
  everything else (label/value/unit, message, coalescing `tag`) is derived generically from the
  triggering sensor. Per-category differences live in a Jinja `cfg` map: `pulse` (red light flash —
  air quality only, via `script.bedroom_alert_pulse` while the lights are above the 3% nightlight, so it
  neither wakes a sleeper nor cuts the bedtime fade short, and Adaptive Lighting then drives the bulbs it
  drove before), `watch` (wrist buzz), `pierce`
  (sound through DND — **severe air quality only**), `recovery` (send an all-clear — a severe alert
  skips it where the moderate recovery covers it). **All notify routes through `script.bedroom_notify`**
  (DND/sleep-aware — see the notification-routing bullet).
  **Each threshold reaches the automation through its `_held` sensor** in `files/templates.yaml`,
  because a `threshold` sensor saves nothing: after an HA start or a source dropout it goes straight
  from `unknown` to `on` when the first reading is past the bound. The held sensor turns on once the
  reading has stayed past the bound for its `delay_on`, and off once it has stayed clear of the whole
  hysteresis band for its `delay_off`. Home Assistant restores its state at a start, and it keeps that
  state while the source has no reading (`threshold_held` in `files/custom_templates/diagnostics.jinja`).
  So a reading that crosses during a restart or a dropout alerts once, a restart while it stays bad
  does not alert again, and an outage alone pushes nothing (offline is `bedroom_sensor_offline_alert`'s
  job). An unclean shutdown can restore a state up to 15 minutes old, and then an alert or a recovery
  can repeat under the same tag. Per-category delay: air quality 30s, battery 1m, watch 1m, humidity
  and temperature 5m. The label-strip is `friendly_name | replace(' high','') | replace(' low','') | replace(' severe','')`.
  **Adding a metric** = one threshold sensor + its `_held` sensor + that sensor in its category's two trigger lists; a **new
  category** = two trigger blocks + one `cfg` entry. Thresholds (incl. the severe cutoffs CO2 2000 /
  PM2.5 100 / VOC 400 / NOx 200) are starting points — tune in the ~2026-06-25 pass.
- **Moderate CO2 and moderate VOC send no alert** (operator, VOC on 2026-12-24 and CO2 on 2026-12-25).
  `binary_sensor.bedroom_co2_high_held` and `binary_sensor.bedroom_voc_high_held` count as stale air for
  the "Open a window?" advice, and the VOC one also starts the air purifier. Both are in neither of the
  alert's moderate trigger lists. `scripts/home_assistant/ha_state_checks.py:_HELD_WITHOUT_ALERT`
  exempts them from the check that every held sensor is wired in.
    - **Severe CO2 and severe VOC alert, and send their own all-clear.** The text is "no longer severe",
      because the reading can still be high then. PM2.5 and NOx send no all-clear for the severe tier,
      because their moderate alert sends one when the reading is back to normal.
- **Notification routing — `script.bedroom_notify` (since 2026-06-18).** The single cross-cutting
  layer EVERY bedroom alert calls (threshold engine, sensor-offline, away). Fields:
  `title, message, tag, watch, pierce` (last two default false), plus `alert_class`, which the
  away-hold below reads. Computes the Android `channel` +
  `importance` from `pierce` and the live **"quiet"** state (`sensor.pixel_watch_3_do_not_disturb_sensor`
  not `off`, `unknown` or `unavailable` — the watch's DND, since the phone's sensor no longer
  exists — OR `input_boolean.bedroom_sleep_mode` on): `pierce` → high-importance "Bedroom critical"
  channel (sounds, can bypass DND); else "Bedroom alerts", **low/silent while quiet**, default
  otherwise. `watch` → also `notify.mobile_app_pixel_watch_3` (the mobile-app notify service; the
  un-prefixed `notify.pixel_watch_3` does NOT exist — every `watch:true` alert raised a
  `service_not_found` Repair per calling automation until fixed 2026-06-20). **One-time phone setup:**
  mark the "Bedroom
  critical" channel as a DND exception in Android (after the first critical alert creates it) — high
  importance alone doesn't pierce DND. Only **severe air quality** sets `pierce`; sensor-offline +
  air-quality set `watch`; battery/humidity/recoveries are routine (silent while quiet, phone-only).
- **Away-hold.** While `person.daniel` is away, `script.bedroom_notify` parks an alert that can
  wait and pushes every other alert at once. `away` is `person.daniel` not in `home`, `unknown`
  or `unavailable`, so a tracker fault reads as home and the alert pushes.
    - **The rule lives in `notify_route`** (`files/custom_templates/notify.jinja`). Each caller
      passes `alert_class`, which says what the alert is about. Two classes can wait: `comfort`
      (how the room feels to a person in it) and `upkeep` (maintenance with no deadline). Every
      other class pushes while away: `power` (mains and UPS), `safety` (smoke, water, extreme
      temperature, an open window, intrusion), `alert_chain` (a sensor, bridge or Home Assistant
      fault that can stop other alerts) and `away_only` (only an absent person can act on it).
      An alert with no class, or a class the macro does not know, also pushes, so a new alert
      reaches the phone until someone decides it can wait. `pierce` pushes whatever the class.
    - **The store is `sensor.bedroom_held_alerts`**, a trigger-based template sensor in
      `files/templates.yaml`. Its `held` attribute maps each tag to a title and a message, and
      its state is the count. Every write is a `bedroom_held_alert` event: `hold` adds or
      replaces a tag, `cancel` removes one, `flushed` removes the tags a digest delivered. The
      `held_after` macro computes the mapping after each event. Home Assistant restores a
      trigger-based sensor's state and attributes, so held alerts survive a restart.
    - **A hold is confirmed before the alert stops.** After the `hold` event, `bedroom_notify`
      waits up to 5 seconds for the tag to appear in the store. If it does not, the alert
      continues to the push path. A store that stops working costs a late push, never a lost
      alert.
    - **A recovery while away cancels the held alert** with the same tag and sends nothing, so a
      condition that clears before anyone returns is never shown. A recovery of a class that
      never waits pushes, like its alert did.
    - **On arrival** (`automation.bedroom_flush_held_notifications`, `person.daniel` to `home`)
      the held alerts go to the phone as one "While you were out (N)" digest, one
      `• title: message` line each. The digest carries no action buttons. The automation fires
      `flushed` only after the push succeeds, so a failed push leaves the alerts held for the
      next arrival. Arriving with nothing held is silent.
    - **An alert pushed while away also leaves a note in the HA panel**, keyed by its tag, and
      its recovery dismisses the note.
    - **To exercise the store and the flush**, run the `held` scenario from the dashboard's
      test card. It parks one test alert and runs the flush, so the phone gets one digest.
    - **HISTORY —** from 2026-06-19 to 2026-11-20 the hold parked alerts as persistent
      notifications and the flush counted `states.persistent_notification`. Home Assistant
      dropped that state domain in release 2023.6, so the flush never ran and no held alert
      reached the phone, UPS on battery included (#9598). The `critical_away` flag of that
      design is replaced by `alert_class`.
- **Actionable notifications (since 2026-06-18).** `bedroom_notify` takes an optional `actions` list
  (`[{action, title}]`, phone-only) → the companion app renders buttons; taps fire
  `mobile_app_notification_action`, dispatched by `automation.bedroom_notification_action` on the
  namespaced `BEDROOM_*` action id. Wired buttons: air-quality bad → **Boost fan**
  (`BEDROOM_BOOST_FAN`: fan_manual on + 100% — persists until button-4/morning reset; moves air,
  doesn't lower CO2); away "Left on" → **Turn back on** (`BEDROOM_AWAY_TURN_ON`: apply_natural +
  apply_fan, ignores home-gates — undo a false-away); and a nightly **bedtime prompt**
  (`automation.bedroom_bedtime_prompt`, alarm-anchored: fires at `sensor.bedroom_winddown_start` =
  next morning alarm − 9h, with a 20:00 fallback on a night with no wind-down of its own; gated: present + not in sleep mode +
  home) → **Start now** (`BEDROOM_START_BEDTIME` → `script.bedroom_bedtime`). Add a button = pass `actions` to
  `bedroom_notify` + a case in the dispatcher.
- **Update-available digest (since 2026-06-18).** `automation.update_available_digest` (homelab-wide,
  no `bedroom_` prefix) — Sunday 10:00, notifies a digest of any `update.*` entity that is `on`
  (Zigbee/sensor firmware + Marketplace integrations — the gap Renovate doesn't cover; LSIO container HA has
  no `update.home_assistant_*`). Generic over `states.update | selectattr('state','eq','on')` so new
  devices join automatically; gated to only fire when ≥1 update is pending. **Notify-only — never
  auto-flashes.** Routine via `bedroom_notify`. Zigbee versions/names are opaque (build ints / IEEE)
  until devices are renamed in Z2M.
- **UPS power-event alert (since 2026-06-18).** `automation.ups_power_event` (homelab-wide, no
  `bedroom_` prefix) — nothing watched the UPS before. Driven off the **raw NUT flags**
  `sensor.apc_ups_status_data` (`OL`=online, `OB`=on battery, `LB`=low battery, `CHRG`=charging — more
  reliable than the friendly status string). Triggers on every `status_data` change and derives the
  edge from `from_state`/`to_state`, **requiring BOTH sides valid (not `unavailable`)** so the
  `unavailable→OL` reconnect on each HA restart can't fire a spurious "Power restored" (same startup-spam
  trap as the sensor-offline recovery; verified `last_triggered=None` post-deploy). The
  power edges: on-battery (`watch`), low battery while on battery (`watch`+`pierce` — server may shut
  down), restored (routine), and low battery with mains on (`watch` — it says the battery is
  recharging, because NUT shuts the servers down on `LB` only together with `OB`). An outage that
  starts with the battery already low sends the critical message. All share one coalescing `ups_power`
  tag. Routes through `bedroom_notify`. The on-battery message says when the
  servers shut down, not how long the battery lasts: NUT powers both nodes off after
  `nut_onbatt_shutdown_delay` (`k8s/roles/nut/defaults/main.yml`), well before the battery is empty.
  The message holds a copy of that number, and `tests/lighting/test_lux_gate_sync.py` fails when the two
  differ.
- **UPS energy for the Energy dashboard (since 2026-06-21).** The NUT integration exposes `ups.load`
  as a **percentage only** — the Energy dashboard needs energy (kWh). Two-hop chain: `sensor.ups_power`
  (`files/templates.yaml`, HA Jinja) converts load% to watts via `load% / 100 * 900`, where **900 W is
  `ups.realpower.nominal` read off the NUT server for THIS unit (APC Back-UPS RS 1500MS2) — change the
  constant if the UPS is swapped**; then a Riemann-sum `integration` platform sensor `sensor.ups_energy`
  (inline `sensor:` in `configuration.yaml` — no HA Jinja, so it's fine in the verbatim-copied file)
  accumulates that to kWh and auto-stamps `device_class: energy` + `state_class: total` (what the
  dashboard requires). `method: left` (load is a step function) + `max_sub_interval: "00:05:00"` so a
  steady load still accrues. Accuracy is a **coarse estimate** (Back-UPS load% is quantized) covering
  **only UPS-connected gear** (server + networking), not the whole home. **Energy-dashboard gotcha
  (UI-only, `.storage/energy`, not YAML):** the "Individual devices" panel is **gated behind a
  configured Electricity Grid source** — with no grid it never appears. With the UPS as the only meter,
  add `sensor.ups_energy` directly as **Grid consumption**; if a whole-home meter is ever added, put
  THAT on grid and demote the UPS to an individual device.
- **Unexpected-occupancy tripwire (since 2026-06-18).** `automation.bedroom_unexpected_occupancy` —
  the bedroom has been occupied for 5 minutes while `person.daniel` is away (not
  home/unknown/unavailable) → a security alert via `bedroom_notify` (`watch: true, pierce: true`).
  The operator chose the 5-minute wait on 2026-12-25: wait, then check again before alerting. Three
  template sensors in `files/templates.yaml` hold the logic, and the automation triggers on the last.
    - **`binary_sensor.bedroom_presence_held`** turns on 30 s after the FP300 first sees someone. It keeps
      its state through an FP300 outage, so a presence that began during one counts from the FP300's return.
    - **`binary_sensor.bedroom_presence_while_away`** turns on when that presence begins with the phone
      already away for over 5 min (the `presence_while_away` macro). So neither a brief away-glitch nor a
      glitch while you are in the room can start it. It turns off when the room empties or the phone comes
      home.
    - **`binary_sensor.bedroom_occupied_while_away`** turns on once the one before it has been on for
      5 minutes (`delay_on`).
    - **A phone that comes home, or a room that empties, during the wait sends nothing.** If someone comes
      back into the room, the wait starts over. The FP300 holds a presence for 60 s after it loses someone
      (`absence_delay_timer`), so a shorter flicker never reaches Home Assistant.
    - **A Home Assistant restart during the wait starts the 5 minutes again**, because Home Assistant
      restores the second sensor and the third evaluates at every start. A restart after the alert does not
      send it again.
    - **A presence first seen in the 5 minutes after a start sends nothing.** A restart can restore an
      "away" up to 15 min old and would raise the alarm on someone who just came home.
    - The fan is off while away, so its airflow does not hold the FP300 on.
- **Sensor-offline alerts (since 2026-06-18).** `bedroom_sensor_offline_alert` (files/automations/alerts.yaml,
  a structural twin of the threshold engine) fires when a
  bedroom-automation dependency goes `unavailable` for 5 min, with a coalescing-tag recovery notice.
  Routed through `script.bedroom_notify` (offline: `watch:true` — wrist buzz, but routine for DND, so
  a dropout overnight doesn't wake you; recovery: routine, phone-only).
  **The 5-min hold is a template sensor's `delay_on`, not a `for:` on the trigger.** Each watched
  device has an offline detector in `files/templates.yaml` (`binary_sensor.bedroom_airgradient_offline`,
  `binary_sensor.bedroom_fp300_offline`, `binary_sensor.tower_fan_offline`), and the automation
  triggers on it. An HA restart cancels a `for:` timer and nothing re-arms it: on 2026-11-29 the
  AirGradient dropped 5 min before a restart and stayed down 18.5 h with no alert (#10802). A template
  sensor restores its last `on` or `off` and evaluates at every start, so `delay_on` re-arms, and a
  device whose outage was not yet reported alerts about 5 min after start. One already reported does
  not alert again. Offline is `to: on` with no `from:`, because a detector with no saved state goes
  `unknown → on`. Recovery is `on → off` only, so it follows an outage the offline alert reported, and
  an `unknown → off` at a start sends nothing. A device
  that recovers while HA is down sends no recovery. The `zigbee_bridge_offline` automation in
  `files/automations/system.yaml` has the same shape: `binary_sensor.zigbee_bridge_offline` turns
  on after the bridge has read anything but `on` for 2 min (#10908).
  Watched (one representative entity per device — Z2M flips all of a device's entities together):
  `sensor.bedroom_airgradient_one_carbon_dioxide`, `binary_sensor.aqara_fp300_presence`,
  `fan.tower_fan`. **Required dependency: Z2M
  availability must be ON** (enabled 2026-06-18 in the zigbee2mqtt role) — without it the battery
  Zigbee FP300 never goes `unavailable` and this automation can't see it fail.
  **The Tap Dial (RDM002) is deliberately NOT watched (removed 2026-06-24).** It's a passive INPUT
  device, so going quiet from disuse trips Z2M's 60-min passive timeout as a routine false positive —
  nothing depends on the dial *reporting* (unlike the FP300/fan/AirGradient, which feed live
  automations). A truly dead dial is still caught by `binary_sensor.bedroom_tap_dial_battery_low`
  (the threshold engine) and is obvious on the next press, so offline detection added only noise.
  An entity's `friendly_name` attribute is EMPTY while `unavailable`, so the push names the device
  from its detector's static `device` attribute. Battery-Zigbee offline detection is inherently
  coarse (~the Z2M passive timeout, 60 min), not minutes — a sleeping radio can't be pinged. Adding
  a watched device = add its detector to `files/templates.yaml`, then add the detector to BOTH
  trigger lists.
- **Window-left-open reminder.** `automation.bedroom_window_left_open` pushes when
  `binary_sensor.bedroom_window_left_open` (`files/templates.yaml`) turns on, 15 minutes after the
  contact opens, and sends the recovery when it turns off. The sensor keeps its state while the contact
  is unavailable. So a contact outage pushes nothing, and a window closed during one clears the reminder
  about 30 s after the contact returns.
- **Home/away automations (since 2026-06-18).** Off `person.daniel` (HA person entity over
  `device_tracker.pixel_9_pro` GPS/Wi-Fi — a different layer than the FP300's ROOM presence).
  `bedroom_away` (two triggers, both `from:"home"`: `leave` at `for:10m`, `failsafe` at `for:30m`)
  turns off `light.bedroom_lights` + `fan.tower_fan` and notifies what was on; silent if nothing
  was on. `bedroom_arrive_home` (`to:"home"`) nudges the fan back (via `script.bedroom_apply_fan`)
  and re-checks lights only if FP300-present (no forced-on). **`bedroom_presence_on` and
  `bedroom_arrive_home` both have a `light.bedroom_lights == off` guard** — they only turn lights
  off→on; if the lights are already on, manual brightness is left untouched. **Load-bearing detail:
  every on-path is gated on `person.daniel == home`** — `bedroom_fan_temperature` + `bedroom_presence_on` get a
  `person home` condition, and `bedroom_morning_reset` wraps its DIRECT `apply_fan` call in
  `if person home` (it bypasses the fan automation's gate). Miss any one and the fan/lights switch
  on in an empty house. **Overrides (`bedroom_manual_off`/`bedroom_fan_manual`) are never written by
  home/away logic** — leave-off is unconditional, arrive routes through the apply_* scripts which
  read the overrides. Known gap: an HA restart while already away misses the `from:"home"` triggers
  (no live transition); the gates still prevent away-on so it self-corrects. Prereq for the
  unexpected-occupancy tripwire backlog item.
