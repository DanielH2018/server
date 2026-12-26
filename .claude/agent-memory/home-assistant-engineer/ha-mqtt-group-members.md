---
name: ha-mqtt-group-members
description: A Zigbee2MQTT group light lists its members in group_entities, not entity_id, and expand() does not open it; a test double that guessed the attribute hid the fault until it was live.
metadata:
  type: project
---

`light.bedroom_bulbs` is an MQTT group light, and `state_attr(..., 'entity_id')` on it reads None. Its
members are in `group_entities`. Only Home Assistant's own `group` platform uses `entity_id`, and only
that kind is opened by `expand()` or by Adaptive Lighting.

**Why:** PR 13596 (2026-12-26) read `entity_id` in six templates. Every test passed, because the three
test doubles had been given the attribute the author assumed. The off retry logged a TypeError. The rejoin
sync and `bedroom_color_track` failed silently, because `expand(None)` is `[]`.

**How to apply:**
- Before a double models a new entity, copy its attribute names from `probe.py ha get states/<id>`. When
  the entity does not exist yet, read the integration's class instead.
- `bedroom_bulb_rejoin_sync`'s test has its own `Room`, apart from `tests/fake_home.py`. Correct both.
- `group_entities` is a capability attribute, so it stays while the group is unavailable.
- To test a template against the real core, play one simulator day with `--journal` and grep the journal.
  The `no_automation_fails` promise reads errors only, and a failed condition logs a warning.
