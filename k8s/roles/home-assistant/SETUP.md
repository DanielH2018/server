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
  layer that respects Do-Not-Disturb and can pierce it for genuinely critical conditions, mirror to
  your watch, and offer one-tap action buttons.

---

## 2. Hardware & integrations

| Device / source | HA integration | Key entities |
|---|---|---|
| 3× Hue color bulbs (Lamp, Left Light, Right Light) | Zigbee2MQTT | grouped as `light.bedroom_lights` |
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

These are **not** captured by `deploy.yml` — they're device/app/UI state:

1. **Marketplace integrations** — install **Adaptive Lighting** and **DREO** via Marketplace *before* deploying
   (a full HA restart loads them; the deploy does that). `configuration.yaml` declares the
   `adaptive_lighting:` block.
2. **Zigbee** — pair the bulbs, Tap Dial, and FP300 in the Z2M UI; name them (Lamp / Left Light /
   Right Light / Tap Dial / Aqara FP300 / Aqara T1). Z2M `availability:` is enabled in the role.
   Then re-apply the device settings in the *Zigbee device settings* table of
   [`docs/lighting-and-presence.md`](docs/lighting-and-presence.md).
3. **Light group** — create the **Bedroom Lights** group (HA Settings → Helpers / group) over the 3
   bulb entities → `light.bedroom_lights`.
4. **Companion apps** (Manage sensors → enable, grant the prompted permission): the phone needs
   only its location (`device_tracker.pixel_9_pro`) and notifications. On the watch: `bedtime_mode`,
   `next_alarm`, `do_not_disturb_sensor`. No automation reads a phone sensor.
5. **Critical notification channel** — after the first `pierce` alert creates the **"Bedroom
   critical"** channel, set it to **Override Do Not Disturb** (Android → Settings → Apps → Home
   Assistant → Notifications → that channel). High importance alone does *not* pierce DND.
6. **Set wake alarms in the phone's Clock** (the watch alarm surfaces via
   `sensor.pixel_watch_3_next_alarm`, which the wake uses).
7. **Default dashboard** — set "Bedroom" as default (Settings → Dashboards → ⋮) — not YAML-settable.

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
config through HA's native `!secret` indirection (see §10c).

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
  UPS/CO2/sensor-offline/Zigbee-bridge alerts.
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
| **Button 3 — Fan character** | toggle oscillation (sweep ↔ fixed) | stop the fan and hold it off (sets fan-manual) |
| **Button 4 — Fan** | fan → auto (clear sleep mode's fan cap and the manual override, re-apply curve; closes the light-dial window) | open or close the **light-dial window** (5 min: the dial then steps the lights ±12%) |
| **Dial** | fan ±1 level (sets fan-manual; max fan is L9); in the light-dial window, brightness ±12% (from off, a right turn lights the natural colour at 12%) | — |

**Phone / watch:**
- **Bedtime mode** (watch) → runs the bedtime routine with a 30-min fade to the nightlight.
- **Next alarm** (watch) → drives the morning wake ramp. Dimming the lights by hand stops it for that
  morning, and a brighter level holds until the ramp passes it.
- **Do Not Disturb** (watch) → routine alerts go silent; critical ones pierce (if you set the
  channel override).
- **Notification buttons** — Boost fan (air quality), Turn back on (away), Start now (bedtime).

---

## 8. Notification model

| Severity | Behavior | Examples |
|---|---|---|
| **Routine** | silent while "quiet" (DND or sleep mode), normal otherwise; phone only | battery, humidity, moderate air quality, sensor-offline recovery, away |
| **Watch** | also buzzes the Pixel Watch | sensor-offline, any air-quality bad |
| **Critical (`pierce`)** | high-importance "Bedroom critical" channel — sounds through DND | **severe** air quality, the occupancy tripwire |

All set per-category in `bedroom_threshold_alert`'s `cfg` map or per-call to `bedroom_notify`.

---

## 9. Tuning guide

| Want to change… | Where |
|---|---|
| Air-quality / humidity / battery / severe thresholds | the `threshold` sensors in `files/thresholds.yaml` (`upper`/`lower`/`hysteresis`) |
| How long a reading must stay past or clear of a threshold before the push | `delay_on` / `delay_off` of its `_held` sensor in `files/templates.yaml` |
| FP300 correction while the AirGradient is out | `FP300_OFFSET_F` in `custom_templates/fan.jinja` |
| Fan curve (start temp / slope / caps / sleep floor) | `fan_target_level` macro in `custom_templates/fan.jinja` (the `ideal`/`cap`/`floor` lines) |
| Wake ramp curve (knees / final brightness) | `wake_brightness` macro in `custom_templates/lighting.jinja` (`mid`/`knee`/`full`); window length in `in_wake_window` |
| Nightlight window | `bedroom_apply_natural` first exception (`sleep_mode` or 00:00–05:00) |
| How long an empty room stays lit after the wake (30 min) | `wake_absence_due` macro in `custom_templates/lighting.jinja`, and `an_empty_room_goes_dark` in `simulator/bedroom/promises/lights.py` |
| Bedtime fade length (30 min) | `transition:` on the `scene.turn_on` in `bedroom_bedtime` (`scripts/wake-and-sleep.yaml`) |
| Away timings (10 / 30 min) | `bedroom_away` trigger `for:` |
| Bedtime prompt time (wind-down: alarm − 9h, or 20:00 on a night with no wind-down of its own) | `sensor.bedroom_winddown_start` (`templates.yaml`) and `fallback_prompt_due` (`custom_templates/lighting.jinja`), consumed by `bedroom_bedtime_prompt` |
| FP300 presence drop-out (desk-sitting), or any FP300 / T1 / Tap Dial device setting | Z2M **device settings** (not git): the *Zigbee device settings* table in [`docs/lighting-and-presence.md`](docs/lighting-and-presence.md) lists every value; set one with the `z2m-device-setting` skill (FP300 presence: mmwave / high / 60 s) |
| Which alerts are critical / watch | `cfg` map in `bedroom_threshold_alert`; flags on `bedroom_notify` calls |

After any edit, redeploy (§ top). Device-level settings (Z2M names, FP300 tuning) live in Z2M's
data volume (a Longhorn PVC backed up daily to R2, not git) — re-apply after a re-pair.

---

## 10. Google Nest Hub Max — voice control + dashboard casting

Two **independent**, self-hosted (no Nabu Casa) integrations with a Nest Hub Max:

- **Voice control** ("Hey Google, turn on the bedroom lights") via HA's **manual
  `google_assistant`** integration → your own Google Cloud project pointed at HA's existing
  public HTTPS endpoint. Authelia is already off for HA, so no per-path bypass is needed.
- **Dashboard casting** (show a Lovelace view on the Hub Max screen) via the local **`cast`**
  integration. **Why `known_hosts`:** HA runs pod-networked in k3s, so it can't discover Cast
  devices over mDNS — `known_hosts` names the Hub Max by IP and skips discovery entirely. Outbound
  pod→LAN traffic works through the node's NAT, so **no host-networking change is needed.**

### 10a. Prerequisite — give the Hub Max a fixed IP
`cast` `known_hosts` needs a stable address. Reserve a DHCP lease for the Hub Max's MAC (home
router, or — if Pi-hole serves DHCP — a `dhcp-host=<MAC>,<IP>` line in
`k8s/roles/pihole/templates/config/pihole-dnsmasq.conf.j2`). Find the MAC in the Google Home app (device → Settings →
Technical information) or the router's lease table. Record the IP for `known_hosts`.

### 10b. Voice control — Google-side (one-time clickops; not captured by `deploy.yml`)
Google's console UI shifts often — the HA docs are authoritative:
<https://www.home-assistant.io/integrations/google_assistant/>. **This is the smart-home /
cloud-to-cloud path** (HomeGraph device control) — NOT "Conversational Actions" (those were sunset
June 2023, <https://developers.google.com/assistant/ca-sunset>; smart-home Actions are explicitly
unaffected). Google has since **moved smart-home dev off the legacy Actions console** to the Google
Home Developer Console — use that. Repo-specific values:

1. **Create a project** at <https://console.home.google.com/projects> (the **Google Home Developer
   Console**) → "Create project" → note the **Project ID**.
2. **Add a Cloud-to-cloud integration → fulfillment URL:**
   `https://home-assistant.daniel-hunter.com/api/google_assistant`
3. **Account linking** (OAuth; HA *is* the auth provider):
   - Authorization URL: `https://home-assistant.daniel-hunter.com/auth/authorize`
   - Token URL: `https://home-assistant.daniel-hunter.com/auth/token`
   - Client ID: `https://oauth-redirect.googleusercontent.com/r/<PROJECT_ID>`
   - Client secret: any non-empty string (HA ignores it); Scopes: `email` (dummy)
4. **Google Cloud Console → enable the HomeGraph API** → create a **service account**, download
   its **JSON key** → also create an **API key** (used by `google_assistant.request_sync`).
5. **Test** the Action, then in the **Google Home app** → *Works with Google* → link
   `[test] <action name>`. Re-sync anytime with "Hey Google, sync my devices" or the
   `google_assistant.request_sync` service.

> Hand off three things from the above: the **Project ID**, the **service-account JSON**, and the
> **HomeGraph API key**. They become the SOPS secrets below.

### 10c. Voice control — repo-side — IMPLEMENTED (2026-06-21)
**Key constraint:** `configuration.yaml` is copied verbatim — it must contain **no** Jinja
`{{ }}` (the `validate-ha-config` hook rejects it). So all templated/secret values go through HA's
native `!secret` indirection backed by a rendered `secrets.yaml`, except the multi-line
service account, which `configuration.yaml` reads with `!include` from a file the init container
installs.

1. **Two SOPS secrets.** `google_assistant_service_account` holds the whole downloaded JSON
   key, and `google_assistant_project_id` the project id (`sops secrets/secrets.yml`;
   both registered in `secrets/secret_rotation.yml`, tier `assisted`).
   No `api_key` (skipped — `request_sync` works via the service account) and no `secure_devices_pin`
   (no locks/covers exposed).
2. **The JSON key has a Secret of its own.** `builder.py:google_sa_secret` writes
   Secret `home-assistant-google-sa`, and the init container installs it as
   `config/google_service_account.json`, mode 600. It is multi-line, so a Flux placeholder
   cannot carry it (target slice R2). **`templates/config/secrets.yaml.j2`** (rendered
   into the role's Secret → `config/secrets.yaml`, mode 600) carries `google_assistant_project_id`,
   plus `external_url` / `internal_url` (these need the `domain` var, which is why they can't
   live in configuration.yaml).
3. **`configuration.yaml`** reads the project id via `!secret` and the JSON via `!include`
   (curated exposure — `expose_by_default` off, so ONLY entities flagged `expose: true` are
   visible to Google):
   ```yaml
   google_assistant:
     project_id: !secret google_assistant_project_id
     service_account: !include google_service_account.json
     report_state: true
     expose_by_default: false
     entity_config:
       light.bedroom_lights: {name: Bedroom Lights, expose: true}
       fan.tower_fan: {name: Bedroom Fan, expose: true}
   ```
   Both files are already carried by the role's ConfigMap/Secret, so editing them rolls the pod
   on the next deploy. Deploy: `ha-edit-automation` step 5.
4. **Finish in the Google Home app:** link the `[test] <action>` (§10b step 5), then say
   "Hey Google, sync my devices". Expose another device later = one more `entity_config` entry with
   `expose: true`, redeploy, resync.

### 10d. Dashboard casting — UI / `.storage` (the `cast` integration is NOT YAML)
Modern HA **rejects** a YAML `cast:` block ("does not support YAML setup") — Cast is a config-entry
integration. `external_url`/`internal_url` are already set (§10c step 2), so only the device list is
left, and it's a one-time UI step:
- **Settings → Devices & Services → + Add Integration → Google Cast.** HA is pod-networked (no
  mDNS), so when prompted add the Hub by IP under **Known hosts = `10.0.0.136`** (or set it later via
  the integration's **Configure**). The Hub must keep that reserved DHCP lease (§10a).
- A `media_player.<hub>` entity then appears. Cast a view from **Developer Tools → Actions** with
  `cast.show_lovelace_view` (target that media_player, `dashboard_path: lovelace`, `view_path: 0`);
  optionally automate it.

> **HA Cast caveat (self-hosted):** needs a publicly-trusted cert (we have the Cloudflare wildcard)
> and the Hub Max to resolve + reach the `external_url`.
>
> If casting misbehaves, do NOT start with DNS, the certificate or the WAF, and do not reach for
> `internal_url`. All three were measured and refuted for the `_connect_hass failed` burst
> (issue #2800). The burst is a pychromecast bug: its socket thread blocks 30s waiting for a
> reply only it can read (issue #2845). `internal_url` is not a switch either: the cast integration calls `get_url(hass,
> require_ssl=True, prefer_external=True)`, which takes `external_url` whenever it is https, so
> reaching `internal_url` means removing the URL the companion app and the Cloudflare route use.
> Start from
> [`docs/platform.md`](docs/platform.md) — "The cast connect-back failure is episodic" — which
> carries the measurement, the traceback that names the cause, the `frontend.js` query that is
> the main usable signal, and why the `_connect_hass failed` query returns nothing whether or
> not the fault is firing.

### 10e. Verify
- `uv run python scripts/home_assistant/validate_ha_config.py` passes; deploy with `ha-edit-automation` step 5 (gates on health).
- `scripts/diagnostics/probe.py ha get error_log` shows no `google_assistant` setup errors (it loads with no
  entities — it's cloud-fulfillment). After adding Cast in the UI,
  `scripts/diagnostics/probe.py ha get states | grep media_player` shows the Hub.
- Voice: "Hey Google, turn on the bedroom lights" toggles `light.bedroom_lights`.
- A `Request for https://homegraph.googleapis.com/v1/devices:requestSync failed: 500` line about
  one second after `Starting Home Assistant` is expected on about half of the starts in a fresh pod.
  It comes from the integration's own sync at start. The likeliest cause is that HomeGraph calls
  HA back at `/api/google_assistant` before the readiness probe has passed, and the probe has a
  30 s initial delay. In-place HA restarts, where the pod stays Ready, have never logged it. The automation
  `google_assistant_resync_after_start` (`files/automations/system.yaml`) repeats the sync 90 s
  after start through `google_assistant.reload`, which is the only call that syncs every linked
  account without a user context.
- The same line about 90 s after `Starting Home Assistant` means the resync failed too, so the
  cause is not start-up timing. Check the service account and the HomeGraph API in the Google
  Cloud console; that step is the operator's.
- Cast: `cast.show_lovelace_view` puts the Bedroom dashboard on the Hub Max screen.
