---
name: ha-ups-replace-battery
description: UPS Replace-Battery (RB flag) coverage — binary_sensor + ups_power_event branch; the strictly-on/off invariant keeps the UPS dashboard's fallback series present
metadata:
  type: project
---

The APC UPS's periodic self-test "Replace Battery" verdict (NUT sets `RB` in `ups.status` →
`sensor.apc_ups_status_data`, a space-separated flag list) is covered on BOTH alert channels.

- **HA-mobile-push channel:** `automation.ups_power_event` (files/automations/system.yaml) carries `was_rb`/
  `is_rb` vars and two `choose:` branches mirroring the OB/LB pattern — RB newly present → watch buzz
  (NOT pierce; it's maintenance, not an imminent cut), RB cleared → routine `recovery: true`. Same
  `ups_power` coalescing tag.
- **Alertmanager channel:** the `UPSReplaceBattery` rule in observability's
  `files/rules/hosts.yaml` pages on nut-exporter's `network_ups_tools_ups_status{flag="RB"}`.
  No alert reads the HA template
  `binary_sensor.apc_ups_replace_battery` (files/templates.yaml, device_class problem). Only the
  UPS dashboard's "Replace-battery self-test" panel reads it, through
  `hass_binary_sensor_state`, as a fallback while nut-exporter is down.

**Load-bearing invariant (don't "fix" it):** the binary_sensor's state expression
`{{ 'RB' in (states('sensor.apc_ups_status_data') or '').split() }}` is deliberately STRICTLY on/off
— it falls back to `off` when the source is unavailable/unknown, never emits `unknown`. Reason:
HA's Prometheus exporter only emits `hass_binary_sensor_state` for a strictly-binary sensor, so its
ABSENCE from the scrape means the whole HA scrape is down. Making it return `unknown` on
source-unavailable would drop it from the scrape whenever NUT blips, and the dashboard's fallback
series would vanish with it.
