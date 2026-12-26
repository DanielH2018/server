# home-assistant-engineer — persistent memory

Index of cross-session learnings for the HA engineer subagent (scope: `project`, so this is
version-controlled). The agent reads the first ~200 lines of this file at the start of every run and
curates it over time. Keep THIS file a concise index; move detail into sibling topic files.

Record only what you *learned the hard way* — device quirks, entity-naming traps, validate/deploy
gotchas, fixes that didn't stick. Do NOT duplicate the role's `CLAUDE.md`/`SETUP.md` (those are the
encyclopedia); link to them instead.

## Learnings
<!-- e.g. - FP300 running-fan presence false-hold → no setting fixes it; accepted, see docs/lighting-and-presence.md -->
- [clear_notification pattern](ha-clear-notification-pattern.md) — DELIVERED Android push ≠ persistent_notification; clear via `message: clear_notification` + `data.tag` (use notify.mobile_app_pixel_9_pro, LAST in the sequence: a renamed slug aborts every later step even under continue_on_error). `bedroom_arrive_home` clears the bedroom_away push.
- [UPS Replace-Battery (RB) coverage](ha-ups-replace-battery.md) — RB branch in ups_power_event + binary_sensor.apc_ups_replace_battery; sensor MUST stay strictly on/off so the UPS dashboard's fallback series stays in the scrape (no alert reads it; UPSReplaceBattery reads nut-exporter). Don't make it emit unknown.
- [An MQTT group lists its members in `group_entities`](ha-mqtt-group-members.md) — `entity_id` reads None there; copy a test double's attributes from the live entity.
- [Removing a feature leaves five things behind](ha-removing-a-feature.md) — simulator stand-ins, files on /config, registry rows, an unused secret, a `Removes-Object:` line.
