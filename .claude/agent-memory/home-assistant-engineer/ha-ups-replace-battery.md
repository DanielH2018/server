---
name: ha-ups-replace-battery
description: UPS Replace-Battery (RB flag) coverage — ups_power_event branch and the UPSReplaceBattery alert; no dashboard or alert reads the HA binary_sensor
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
  No alert and no dashboard reads the HA template
  `binary_sensor.apc_ups_replace_battery` (files/templates.yaml, device_class problem). The UPS
  dashboard's "Replace-battery flag" panel reads nut-exporter alone.
