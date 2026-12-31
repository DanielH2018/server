# Replacing the Zigbee Radio

A dead coordinator (the SLZB-06MU) does not have to mean pairing every device again.
Zigbee2MQTT can form the same network on a replacement radio from `coordinator_backup.json`.
Nobody has run these steps or commands yet, so treat the restore behaviour as read from the source,
not observed.

## Steps

Every step that writes is operator-only.

1. Stop Zigbee2MQTT and keep Flux from starting it: follow *To stop the app* in
    [*Stopping the app, and starting it again*](longhorn-disaster-recovery.md#stopping-the-app-and-starting-it-again),
    for the tag `zigbee2mqtt`. If the volume is also gone, restore it first
    ([*Restoring a volume under its own name*](longhorn-disaster-recovery.md#restoring-a-volume-under-its-own-name)).
1. Start a pod named `z2m-files` that mounts the volume. Take the pod in
    [*Copying data back from a backup*](longhorn-disaster-recovery.md#copying-data-back-from-a-backup),
    and give it one volume: the claim `zigbee2mqtt-data`, mounted read-write at `/data`.
1. Copy both files off the volume, before anything starts Zigbee2MQTT against the new radio:

    ```bash
    sudo k3s kubectl -n homelab cp z2m-files:/data/coordinator_backup.json ./coordinator_backup.json
    sudo k3s kubectl -n homelab cp z2m-files:/data/database.db ./database.db
    ```

1. Raise the frame counter in place. Add an offset to `network_key.frame_counter`, then delete the
    pod:

    ```bash
    sudo k3s kubectl -n homelab exec -it z2m-files -- vi /data/coordinator_backup.json
    sudo k3s kubectl -n homelab delete pod z2m-files
    ```

    To size the offset, compare that field with the same field in an older backup of the volume, such
    as the previous day's R2 backup. Use at least ten times the daily growth, and never less than
    100000.

1. Power off the old coordinator if it still runs. The radio accepts one client, and two radios on
    the same PAN conflict.
1. Flash the replacement to the firmware in the table below: the same SMLIGHT core firmware and the
    same Zigbee build `20250220`, in coordinator mode. That build is known to be in the EZSP 13 to 19
    range the adapter accepts. If that build is unavailable, use a build whose release notes state an
    EZSP version in that range. A build outside the range stops Zigbee2MQTT at startup with
    `Adapter EZSP protocol version (...) is not supported by Host`.
1. Copy the old IEEE address onto the new radio, following Zigbee2MQTT's "copy the IEEE address"
    guide. The address is `coordinatorIeeeAddress` in the backup.
1. Give the replacement the old address and port. Either reserve `10.0.0.127` for it on the LAN and
    set its Zigbee TCP port to 6638, or change `slzb_ip` in `estate/vars.yml`. That variable feeds
    both the Zigbee2MQTT config and the reachability probe in
    `k8s/roles/observability/templates/config/prometheus.yml.j2`, so changing it is a merged change.
1. Start Zigbee2MQTT: follow *To start the app again* in
    [*Stopping the app, and starting it again*](longhorn-disaster-recovery.md#stopping-the-app-and-starting-it-again).
    Once the new radio answers on port 6638, the pod connects with no manual restart. The log reads
    `Forming from backup` and then `restored`.
1. Check the devices. Each one reports within its availability timeout. Toggle a bulb and press the
    Tap Dial. A device that stays offline may need a power cycle, and pairing it again is the last
    resort.

After the first run, record its date here and how many devices needed attention.

## The coordinator's recorded firmware

The SLZB's own API reported this on 2026-11-14, from `http://<slzb_ip>/ha_info`, which needs a
login since then. The operator updated the core firmware alone on 2026-12-29:

| Field | Value |
|---|---|
| `model` | `SLZB-06MU` |
| `sw_version` (SMLIGHT core firmware) | `v3.4.7`, `fw_channel` release |
| `zb_hw` (radio chip) | EFR32MG21 |
| `zb_version` (Zigbee firmware build) | `20250220` |
| `zb_type` | `0`, coordinator |

Zigbee2MQTT logs the radio's own version at each start, on its `Coordinator firmware version`
line, which needs no login. On 2026-12-29, after the core firmware update, it read EmberZNet
`8.0.2 [GA]` build 397, EZSP protocol version 14.

The `zb_version` field is a build date, not an EmberZNet version. The ember adapter refuses a radio
whose EZSP version is outside 13 to 19, the `EZSP_MIN_PROTOCOL_VERSION` and
`EZSP_PROTOCOL_VERSION` constants in zigbee-herdsman's [`ezsp/consts.ts`][herdsman-consts].
Re-read the version on the SLZB's own page and the `Coordinator firmware version` log line after
any firmware update, and change this section in the same edit.

[herdsman-consts]: https://github.com/Koenkk/zigbee-herdsman/blob/master/src/adapter/ember/ezsp/consts.ts

## What the restore carries, and what it does not

The zigbee-herdsman ember adapter writes the backup (`EmberAdapter.backup`). It holds the PAN
ID, extended PAN ID, channel, network key, the network key's frame counter, the hashed trust
centre link key and the old coordinator's IEEE address. It does not carry these:

- **The coordinator's IEEE address on the new radio.** The restore stores the old address but
  never writes it. The new radio keeps its own address, and Zigbee2MQTT logs
  `Coordinator address changed`. Zigbee2MQTT's FAQ says to copy the old adapter's IEEE address
  into the new one when moving to another adapter. Whether the paired devices keep working
  without that copy has not been tested here.

- **A frame counter increment.** The restore passes the backup's `network_key.frame_counter`
  to `ezspSetNWKFrameCounter` unchanged, in `formNetwork` in zigbee-herdsman's
  [`emberAdapter.ts`][herdsman-ember]. A device drops a frame whose counter is not above the
  last one it saw from the coordinator. Zigbee2MQTT writes the backup at startup only when the
  file is missing, daily, and on a clean stop. A dead coordinator gets no clean stop, so the
  backup can be up to a day behind.

  **The backup's age sets no safe threshold; the frames the coordinator sent after it do.**
  Without an offset, a backup of any age leaves the new coordinator below the counter that
  devices last saw. The devices then ignore it until it has sent that many frames again,
  which can take as long as the backup is old. With an offset larger than those frames, age
  does not matter. Step 4 therefore raises the counter before the restore. The
  counter is 32-bit, and the adapter warns only above `0xfeeeeeee` (about 4.0 billion), so
  a generous offset costs nothing.

- **Device tables.** The backup holds no child or routing table, and its per-device link keys
  are empty with Zigbee2MQTT's defaults. Devices re-announce and routes rebuild on their own.
  A battery device that stays silent may need a button press or a power cycle.

- **The SLZB's own settings.** Its IP address, coordinator mode and port 6638 live on the
  device, not in the backup.

The adapter restores only when every one of these holds; otherwise it forms a new network
from config and logs `Config does not match backup`:

- The new radio is on no network, or on one whose PAN ID, extended PAN ID or key differs from
  config, which the adapter then leaves.
- The backup's PAN ID, extended PAN ID and network key match config. They do here because
  config pins all three (`network_key`, `pan_id` and `ext_pan_id` in
  `k8s/roles/zigbee2mqtt/templates/config/configuration.yaml.j2`).
- The backup's channel is in config's channel list. Config sets none
  (`k8s/roles/zigbee2mqtt/templates/config/configuration.yaml.j2`), so Zigbee2MQTT's default
  list applies, which is channel 11 alone.
- The backup file records EZSP version 12 or later (`BACKUP_OLDEST_SUPPORTED_EZSP_VERSION`).
  The adapter renames an older file to `.old` and forms fresh. This floor applies to the
  backup file. The radio itself must still run EZSP 13 to 19, as the firmware section says.

A fresh network means every device has to rejoin, and the new radio is then on that network.
If that happens, stop and read the log before trying again.

[herdsman-ember]: https://github.com/Koenkk/zigbee-herdsman/blob/master/src/adapter/ember/adapter/emberAdapter.ts
