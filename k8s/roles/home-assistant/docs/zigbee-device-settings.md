# home-assistant — Zigbee device settings

The bedroom's Zigbee settings that git does not hold, and how to restore them after a re-pair.
[`lighting-and-presence.md`](lighting-and-presence.md) says how the automations use these devices.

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
| `presence_detection_options` | `mmwave` | deliberate | re-apply | Radar only, so a stationary person holds presence; PIR sees only motion. See *The FP300's settings and its accepted limits* in [lighting and presence](lighting-and-presence.md). |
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
| `detection_period` | `5` | deliberate | re-apply | Seconds. The factory default, kept on purpose: it is the fast end, and reports land 2-9 s after a light switch. Range 1-59. See *Aqara T1 ambient light sensor* in [lighting and presence](lighting-and-presence.md). |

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
