# zigbee2mqtt — Zigbee coordinator bridge (SLZB-06MU → MQTT)

Zigbee2MQTT 2.x (the image key in `k8s/roles/zigbee2mqtt/defaults/main.yml`) bridging the
network-attached SLZB-06MU coordinator into MQTT/Home Assistant.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=zigbee2mqtt` gates the rollout
- **Images:** `ghcr.io/koenkk/zigbee2mqtt` (`zigbee2mqtt_k8s_image`), `alpine`
  (`k8s_alpine_image`)
- **Route:** `zigbee2mqtt.local.<domain>` (LAN only), Authelia one_factor
- **Claim:** `zigbee2mqtt-data` (daily -> R2)
<!-- /generated_from -->

- **Host: daniel-box (k8s).** This role's Secret renders `templates/config/configuration.yaml.j2`.
  Edit Z2M config HERE, then merge; `promote` applies it.
- **Port:** 8080 · reaches the coordinator at `tcp://{{ slzb_ip }}:6638`, broker at the
  in-cluster `mosquitto` Service name
- Its Kustomization depends on mosquitto's. The Deployment is `Recreate`
  and the SLZB-06MU coordinator accepts one client, so a change that rolls the pod drops every
  Zigbee device from MQTT until the new pod connects.
- **A failed revision holds, and a volume revert is not the first answer.** The coordinator's
  NVRAM holds the network key and frame counters, so a reverted volume can silence paired
  devices, which is why `k8s_autodeploy` is false. Weigh a forward fix before the revert runbook in
  `docs/recovery/drills/volume-snapshot-drills.md`.

## Notable

- **Network coordinator, not USB.** The SLZB-06MU is reached as `serial.port: tcp://<ip>:6638`,
  `adapter: ember` (Silabs EFR32 EmberZNet). The pod needs no host network and no device mapping.
- **`configuration.yaml` is templated** (`data/configuration.yaml`) and is the source
  of truth — overwritten on deploy. The **Zigbee network identity is pinned**
  (`network_key` from SOPS `zigbee_network_key`, `pan_id`/`ext_pan_id` from
  `k8s/vars.yml:zigbee_pan_id` and `k8s/vars.yml:zigbee_ext_pan_id`) so a
  redeploy can NEVER regenerate it and un-pair every device. Do not switch these to GENERATE.
- **Device/pairing state is Z2M-owned, NOT templated:** `data/database.db`,
  `coordinator_backup.json`, `devices.yaml`, `groups.yaml`. All on the `zigbee2mqtt-data`
  Longhorn PVC, backed up daily to R2 (the tier is in the generated block above).
  Losing the PVC = re-pair everything. **Friendly names** (Lamp / Left Light / Right Light /
  Tap Dial / Aqara FP300) live here too — set via the Z2M UI or
  the `zigbee2mqtt/bridge/request/device/rename` MQTT request `{"from":"<ieee>","to":"<name>"}`.
  **Per-device settings** (exposed as HA number/select entities) are also Z2M-owned device state —
  e.g. the FP300 presence tuning (`presence_detection_options`/`motion_sensitivity`/`absence_delay_timer`,
  see `k8s/roles/home-assistant/docs/zigbee-device-settings.md`). Re-apply via `zigbee2mqtt/<name>/set` after a re-pair.
- **The group `Bedroom Bulbs` carries every command to the bedroom lights.** It holds `Lamp`,
  `Left Light` and `Right Light`, and Home Assistant's `light.bedroom_lights` has it as its only member
  (`k8s/roles/home-assistant/files/configuration.yaml`). `groups.yaml` keeps it, and each bulb keeps its own
  membership, so a re-paired bulb must be added again. To make it, use *Groups* in the Z2M UI, or publish
  `{"friendly_name":"Bedroom Bulbs"}` to `zigbee2mqtt/bridge/request/group/add` and then
  `{"group":"Bedroom Bulbs","device":"<name>"}` to `zigbee2mqtt/bridge/request/group/members/add` for each
  bulb. Each add needs the bulb's reply, so repeat one whose answer is not `"status":"ok"`.
- **Renaming a device keeps its HA entity_ids (sticky, IEEE-based unique_id) but MOVES its raw MQTT
  topic** to `zigbee2mqtt/<new name>`. So a rename is zero-cascade for entities
  referenced by `entity_id` (e.g. the bulbs in the `light.bedroom_lights` group, the Tap Dial's
  `sensor.0x…_battery`) — only consumers of the *raw topic* break. The Tap Dial automation
  (`bedroom_tap_dial_control`) triggers on `zigbee2mqtt/Tap Dial` (the raw topic), so a rename breaks it.
  Entity_ids stay IEEE-based until separately renamed in the HA UI (display names follow
  the Z2M name regardless).
- **HA discovery on** (`homeassistant.enabled: true`) — paired devices auto-appear in HA via
  the MQTT integration; no per-device HA config.
- **Availability tracking is on.** `availability.enabled: true` (off by default
  in Z2M 2.x) publishes `online`/`offline` to `zigbee2mqtt/<device>/availability` and adds
  `availability_topic` to the HA discovery configs, so a dropped device's HA entities go
  `unavailable` — consumed by HA's `bedroom_sensor_offline_alert`. `active.timeout` (10 min) =
  mains/routed devices (the Hue bulbs), actively pinged; `passive.timeout` (60 min) = battery
  end-devices (FP300, Tap Dial), judged on last-seen only since pinging a sleeping radio drains it.
  60 min is a STARTING POINT (Z2M default is 1500 min/25h): the FP300 is very chatty, so 60 min
  catches its dropout within the hour. The Tap Dial checks in only about every 124 min, so it has
  a per-device `availability` timeout rather than a higher global value.
  `k8s/roles/home-assistant/docs/zigbee-device-settings.md` records it. Verify after deploy (from daniel-box):
  `kubectl -n homelab logs deploy/zigbee2mqtt | grep "/availability'"` should show `online` publishes.
- **The coordinator is monitored at the infra level.** A blackbox_exporter
  `tcp_connect` probe of `{{ slzb_ip }}:6638`, the `zigbee2mqtt` target of the `blackbox-extra`
  job in `k8s/roles/observability/templates/config/prometheus.yml.j2`, which the
  `ExtraProbeFailed` rule warns on Discord about once the coordinator has been gone about 17
  minutes. It does so even if HA or MQTT is down, catching an `EHOSTUNREACH` like an accidental unplug, which a
  pod-level health check misses (Z2M stays running while it crash-loops against an unreachable
  radio). The quick alert is Home Assistant's `zigbee_bridge_offline` automation, after 2 minutes.
  It triggers on `binary_sensor.zigbee_bridge_offline`, which reads Z2M's MQTT Last-Will from
  `binary_sensor.zigbee2mqtt_bridge_connection_state` and re-arms at every HA start.
- **Why the container restarts.** `k8s/roles/zigbee2mqtt/docs/zigbee2mqtt-restarts.md` has the evidence.
  - *Coordinator socket reset.* `Z2M_WATCHDOG` in `k8s/roles/zigbee2mqtt/builder.py` restarts the
    stack in-process, so it adds no container restart.
  - *Coordinator off the network.* The pod crash-loops until the device answers, and
    `ExtraProbeFailed` warns on Discord after about 17 minutes. The fix is on the device side: its power and switch port.
  - *Broker not ready at first start.* The `mqtt-broker-wait` init container starts z2m only once
    mosquitto answers an anonymous MQTT CONNECT with a CONNACK, so the pod spec carries no
    credential. After 180 s it fails, and the pod shows `Init:CrashLoopBackOff`.
- **Commands to the bedroom bulbs have failed often since 2026-12-15, and the cause is open.**
  Return-route errors for the bulbs and the coordinator's total of unacknowledged frames rose
  together. `k8s/roles/zigbee2mqtt/docs/zigbee2mqtt-bulb-routes.md` has the onset, what is
  ruled out, what to try and the queries. The share of bulb checks that find a bulb out of step,
  under *Check that the bulbs agree* there, decides whether a change worked. The coordinator's
  total is supporting evidence.
- **Pairing is closed by default** (no `permit_join` in 2.x). Enable join from the Z2M UI
  (`zigbee2mqtt.local.<domain>`, LAN or WireGuard only) when adding devices, then disable.

## Add a device

1. Open pairing in the Z2M UI at `zigbee2mqtt.local.<domain>`, pair the device, then close pairing.
1. Name it, as the *Device/pairing state* note above says.
1. Give a battery device its alert: the three edits in
   `k8s/roles/home-assistant/files/thresholds.yaml`, at *Adding a battery*.
1. Give it an offline detector, or a reason for none:
   `k8s/roles/home-assistant/docs/alerts-and-notifications.md`, *Sensor-offline alerts*.
1. Add its dashboard tile to `k8s/roles/home-assistant/files/ui-lovelace.yaml`.
1. Record its settings in `k8s/roles/home-assistant/docs/zigbee-device-settings.md`.
1. Run `uv run python scripts/home_assistant/ha_state_model.py refresh`
   (`k8s/roles/home-assistant/docs/testing-and-tooling.md`, *Trap: the entity snapshot is blind to
   disappearances*).
1. Add it to the simulator: `k8s/roles/home-assistant/docs/bedroom-simulator.md`, *Add a device*.

## Replacing the coordinator

`docs/recovery/zigbee-radio.md` has the steps, the recorded firmware and what a restore from
`coordinator_backup.json` carries. Change its firmware table in the same edit as any firmware update.

## Editing

- Z2M cfg: `templates/config/configuration.yaml.j2`, which `k8s/roles/zigbee2mqtt/builder.py:config_secret` renders into the Secret
- Manifests: `k8s/roles/zigbee2mqtt/builder.py`. The Service and the IngressRoutes come from
  `scripts/renderer/builders/edge.py`, off the `containers_list` entry.
