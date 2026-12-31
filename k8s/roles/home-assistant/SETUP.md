# Bedroom Home Assistant — Setup & Reference

A human-readable guide to the bedroom automation suite: what it does, how to set it up from
scratch, how to operate it day-to-day, and where to tune it. For implementation gotchas while
*editing* the config, see [`CLAUDE.md`](CLAUDE.md). Per-feature design rationale lives in
the commits that shipped each feature; this guide arrived in `81232dca7`.

Everything is managed from the repo — **git is the source of truth; HA UI edits are overwritten on
deploy.** Flux applies the role (its entry is in `k8s/services.yml`), so merge the change and `promote` applies it.
Nothing applies it by hand.

---

## 1. What it does (at a glance)

- **Lighting** follows room presence (Aqara FP300) with an Adaptive-Lighting sun curve, a gentle
  morning wake ramp tied to your real alarm, and a dim nightlight (hold Button 2) for night trips.
  Once you're in sleep mode the room stays dark on its own — presence won't auto-light you until
  morning.
- **The fan** (DREO tower) tracks temperature on a smooth curve, with quieter caps at night / in
  sleep mode.
- **A bedtime routine** sets the room up for sleep; **home/away** turns everything off when you
  leave; an **occupancy tripwire** alerts if someone's in the bedroom while you're out.
- **Alerts** (air quality, battery, humidity, sensor-offline) all flow through one notification
  layer that respects Do-Not-Disturb, can pierce it for genuinely critical conditions, and mirrors to
  your watch.

---

## 2. Hardware & integrations

| Device / source | HA integration | Key entities |
|---|---|---|
| 3× Hue color bulbs (Lamp, Left Light, Right Light) | Zigbee2MQTT | in the Zigbee group `Bedroom Bulbs`, shown as `light.bedroom_lights` |
| Hue Tap Dial (RDM002) | Zigbee2MQTT (raw topic `zigbee2mqtt/Tap Dial`) | `sensor.0x001788010f0ccda4_battery` |
| Aqara FP300 presence sensor | Zigbee2MQTT | `binary_sensor.aqara_fp300_presence` / `_pir_detection`, `sensor.aqara_fp300_{illuminance,temperature,humidity,battery,target_distance}` |
| Aqara T1 light sensor (GZCGQ11LM) | Zigbee2MQTT (Z2M name `Aqara T1`) | `sensor.aqara_t1_{illuminance,battery,voltage}`, `number.aqara_t1_detection_period` — drives the auto-light lux gate (`< 90` lux) since 2026-09-01 |
| AirGradient ONE air monitor | AirGradient (local) | `sensor.bedroom_airgradient_one_{carbon_dioxide,pm2_5,voc_index,nox_index,temperature,humidity}` |
| DREO tower fan | `dreo` (Marketplace, cloud) | `fan.tower_fan` |
| APC UPS | NUT | (power monitoring) |
| Pixel 9 Pro + Pixel Watch 3 | HA companion apps | `person.daniel`, `device_tracker.{pixel_9_pro,pixel_watch_3}`, `sensor.pixel_watch_3_{do_not_disturb_sensor,next_alarm}`, `binary_sensor.pixel_watch_3_bedtime_mode`, `notify.mobile_app_pixel_9_pro`, `notify.mobile_app_pixel_watch_3` |
| Adaptive Lighting | Marketplace | `switch.bedroom_adaptive_lighting_bedroom` (master), `switch.adaptive_lighting_bedroom_adaptive_lighting_sleep_mode_bedroom` |

---

## 3. One-time setup (recreating from scratch)

These are **not** in git — they're device/app/UI state:

1. **Marketplace integrations** — install **Adaptive Lighting** and **DREO** via Marketplace *before* deploying
   (a full HA restart loads them; the deploy does that). `configuration.yaml` declares the
   `adaptive_lighting:` block.
2. **Zigbee** — pair the bulbs, Tap Dial, and FP300 in the Z2M UI; name them (Lamp / Left Light /
   Right Light / Tap Dial / Aqara FP300 / Aqara T1). Put the three bulbs in a Z2M group named
   `Bedroom Bulbs`. Z2M `availability:` is enabled in the role.
   Then re-apply the device settings in the tables of
   [`docs/zigbee-device-settings.md`](docs/zigbee-device-settings.md).
3. **Companion apps** (Manage sensors → enable, grant the prompted permission): the phone needs
   only its location (`device_tracker.pixel_9_pro`) and notifications. On the watch: `bedtime_mode`,
   `next_alarm`, `do_not_disturb_sensor`. No automation reads a phone sensor.
4. **Critical notification channel** — after the first `pierce` alert creates the **"Bedroom
   critical"** channel, set it to **Override Do Not Disturb** (Android → Settings → Apps → Home
   Assistant → Notifications → that channel). High importance alone does *not* pierce DND.
5. **Set wake alarms in the phone's Clock** (the watch alarm surfaces via
   `sensor.pixel_watch_3_next_alarm`, which the wake uses).
6. **Default dashboard** — set "Bedroom" as default (Settings → Dashboards → ⋮) — not YAML-settable.

---

## 4. Files in this role

Every HA config file lives under `files/` and ships **verbatim** — `builder.py:configmaps`
carries each one into the cluster with `role_file`, and the Deployment's init container
installs them onto the `/config` PVC on every pod start. A file ships only once it is named in
one of the four `home_assistant_*_files` lists in `defaults/main.yml`; the validator fails when
a list and its directory disagree. `files/automations/README.md` and `files/scripts/README.md`
give the merge rules and add-a-file steps for those two trees; [`CLAUDE.md`](CLAUDE.md) ("The
one convention that breaks edits") covers the rest, including why HA Jinja can't go inline in
`configuration.yaml`/`customize.yaml`/`ui-lovelace.yaml`.

The one exception is `templates/config/secrets.yaml.j2` — the only genuinely Jinja-templated
config file, rendered into the role's Secret, feeding the rest of the
config through HA's native `!secret` indirection.

---

## 5. Helpers & sensors

`state/STATE.md` (generated — do not hand-edit) lists every coordination helper with its entity
and purpose. The threshold binary-sensors (`files/thresholds.yaml`) and the wake-start template
sensor (`files/templates.yaml`) are documented in `docs/alerts-and-notifications.md`,
`docs/climate-and-air.md`, and `docs/lighting-and-presence.md` respectively; tuning their
thresholds and curves is §9 below.

---

## 6. Scripts and automations

The suite ships its scripts in `files/scripts/*.yaml` and its automations in
`files/automations/*.yaml`, one topic per file. What each one does is documented at its point
of use:

- **`docs/lighting-and-presence.md`** — presence, Adaptive Lighting, the Tap Dial, the lux gate,
  manual override, bedtime and wake.
- **`docs/alerts-and-notifications.md`** — threshold alerts, `bedroom_notify` routing, away-hold,
  UPS/sensor-offline/Zigbee-bridge alerts.
- **`docs/climate-and-air.md`** — fan control, the dashboard, outdoor AQI and the window advisor.
- **`docs/platform.md`** — auth, Marketplace, entity naming, the PVC, pod networking.
- The file headers in `files/automations/*.yaml` and `files/scripts/*.yaml` carry the per-file
  rationale (e.g. `system.yaml`'s header on why the Zigbee-bridge alert exists alongside the
  per-device offline alert).

`scripts/diagnostics/probe.py ha verify-automations` reads the live list against
`files/automations/*.yaml` — use it rather than a hand-maintained count, which drifts.

---

## 7. Operator controls

**Tap Dial (RDM002):**

| Control | Press / Rotate | Hold |
|---------|----------------|------|
| **Button 1 — Power** | toggle: on → natural (Adaptive Lighting, ungated); off → off + stay-off | reset to auto (clear overrides, re-sync lights lux-gated + fan; resumes a stopped wake light) |
| **Button 2 — Sleep** | Bedtime routine: lights that are on fade and go off in about 20 s; it also stops the wake light | sleep toggle: in sleep mode + lights on → all off (room dark, fan stays quiet); otherwise → nightlight (warm ~3%) |
| **Button 3 — Fan character** | toggle oscillation (sweep ↔ fixed) | stop the fan and hold it off (sets fan-manual); Sleep ends an "off" over 30 min old |
| **Button 4 — Fan** | fan → auto (clear sleep mode's fan cap and the manual override, re-apply curve; closes the light-dial window) | open or close the **light-dial window** (5 min: the dial then steps the lights ±12%) |
| **Dial** | fan ±1 level (sets fan-manual; max fan is L9); in the light-dial window, brightness ±12% (from off, a right turn lights the natural colour at 12%) | — |

**Phone / watch:**
- **Bedtime mode** (watch) → runs the bedtime routine with a 30-min fade to the nightlight.
- **Next alarm** (watch) → drives the morning wake ramp. Dimming the lights by hand stops it for that
  morning, and a brighter level holds until the ramp passes it.
- **Do Not Disturb** (watch) → routine alerts go silent; critical ones pierce (if you set the
  channel override).

---

## 8. Notification model

| Severity | Behavior | Examples |
|---|---|---|
| **Routine** | silent while "quiet" (DND or sleep mode), normal otherwise; phone only | battery, humidity, moderate air quality (not CO2 or VOC, which alert only when severe), sensor-offline recovery, away |
| **Watch** | also buzzes the Pixel Watch | sensor-offline, any air-quality bad |
| **Critical (`pierce`)** | high-importance "Bedroom critical" channel — sounds through DND | **severe** air quality (indoors or outdoors), the occupancy tripwire, a low UPS battery during a power cut, "Close the window" in severe smoke |

All set per-category in `bedroom_threshold_alert`'s `cfg` map or per-call to `bedroom_notify`.

---

## 9. Tuning guide

| Want to change… | Where |
|---|---|
| Air-quality / humidity / battery / severe thresholds | the `threshold` sensors in `files/thresholds.yaml` (`upper`/`lower`/`hysteresis`) |
| How long a reading must stay past or clear of a threshold before the push | `delay_on` / `delay_off` of its `_held` sensor in `files/templates.yaml` |
| FP300 correction while the AirGradient is out | `FP300_OFFSET_F` in `custom_templates/fan.jinja` |
| Fan curve (start temp / slope / caps / sleep floor) | `fan_target_level` macro in `custom_templates/fan.jinja` (the `ideal`/`cap`/`floor` lines) |
| Automatic light level by time of day, and how much daylight dims it | `natural_brightness` macro in `custom_templates/lighting.jinja` (the `base` / `least` pairs) |
| Wake ramp curve (knees / final brightness) | `wake_brightness` macro in `custom_templates/lighting.jinja` (`mid`/`knee`/`full`); window length in `in_wake_window`, `wake_release_due` and `wake_absence_due` (45 and 75 follow from it) |
| How old a fan "off" must be for Sleep to end it (30 min; 2 h after the end of a Sleep that kept it) | `FAN_OFF_HOLD_S` and `FAN_OFF_SLEPT_HOLD_S` in `custom_templates/fan.jinja` |
| Nightlight window (sleep mode, or 00:00–05:00) | `natural_exception` macro in `custom_templates/lighting.jinja` (`h < 5`), and the matching `now().hour >= 5` in `bedroom_color_track` (`automations/lighting.yaml`) |
| Fan night hours (22:00–06:00) | `is_night` in `scripts/fan.yaml`; in `automations/fan-and-air.yaml`, the `22:00:00` and `06:00:00` triggers and its own `is_night` |
| Weekday wake without a watch alarm (05:00) | the `now().hour == 5` condition of `bedroom_fallback_wake` (`automations/wake-and-sleep.yaml`) |
| End of a night with no alarm (09:00) | two places: the `09:00:00` trigger of `bedroom_morning_reset` (`automations/wake-and-sleep.yaml`), and `hour >= 9` in `night_ends_without_a_wake` (`custom_templates/lighting.jinja`) |
| Light level below which the lamps turn on (90 lux) | two places: `auto_light_allowed` in `custom_templates/lighting.jinja`, and `below:` in the trigger of `bedroom_presence_on` (`automations/lighting.yaml`) |
| Open-window reminder (15 min) | `delay_on` of `Bedroom window left open` in `templates.yaml` |
| Update list (Sunday 10:00) | the `10:00:00` trigger and the `weekday() == 6` condition in `automations/system.yaml` |
| How long an empty room stays lit after the wake (30 min) | `wake_absence_due` macro in `custom_templates/lighting.jinja`, and `an_empty_room_goes_dark` in `simulator/bedroom/promises/lights.py` |
| Bedtime fade length (30 min) | `transition:` on the `scene.turn_on` in `bedroom_bedtime` (`scripts/wake-and-sleep.yaml`) |
| Away timings (10 / 30 min) | `bedroom_away` trigger `for:` |
| FP300 presence drop-out (desk-sitting), or any FP300 / T1 / Tap Dial device setting | Z2M **device settings** (not git): [`docs/zigbee-device-settings.md`](docs/zigbee-device-settings.md) lists every value; set one with the `z2m-device-setting` skill (FP300 presence: mmwave / high / 60 s) |
| Which alerts are critical / watch | `cfg` map in `bedroom_threshold_alert`; flags on `bedroom_notify` calls |

After any edit, redeploy (§ top). Device-level settings (Z2M names, FP300 tuning) live in Z2M's
data volume (a Longhorn PVC backed up daily to R2, not git) — re-apply after a re-pair.

---

## 10. The Nest Hub Max keeps a fixed IP

`hosts/components/pi-power-wake` pings the Hub at `10.0.0.136` to learn that mains power is back, so
its address never moves and the Hub stays plugged in. Reserve a DHCP lease for the Hub Max's
MAC (home router, or — if Pi-hole serves DHCP — a `dhcp-host=<MAC>,<IP>` line in
`k8s/roles/pihole/templates/config/pihole-dnsmasq.conf.j2`). Find the MAC in the Google Home app
(device → Settings → Technical information) or the router's lease table.

Home Assistant is not linked to Google, so the Hub does not control the lights or the fan by voice
(operator, 2026-12-25).
