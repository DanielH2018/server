---
name: z2m-device-setting
description: Persist a Zigbee2MQTT device setting (Aqara/Hue tuning like FP300 motion_sensitivity, absence_delay_timer, presence_detection_options) via an authenticated MQTT publish. Use when tuning a Zigbee device's behavior. These settings are NOT git-managed and must be re-applied after a re-pair — this skill also reminds you to record them.
allowed-tools: Bash
---

Set a Zigbee2MQTT **device** setting at runtime. Z2M and Mosquitto run in the k3s cluster on
daniel-box (`k8s/roles/zigbee2mqtt/`, `k8s/roles/mosquitto/`). The broker has the pinned VIP
`k8s/vars.yml:mqtt_k8s_vip` and requires auth (`k8s/roles/mosquitto/builder.py:config_secret`).
Its NetworkPolicy refuses a connection from daniel-server and from any device on the LAN, so run
the script from the repo root on daniel-box. The MQTT clients it runs come from the
`mosquitto-clients` Debian package, which the `claude-code` host component
(`hosts/components/claude-code/component.yml`) installs.

## Who runs it

A Claude session on daniel-box runs the script itself, whether it runs as the agent user
`claude` or as `ubuntu`, and so does the operator. Hand over no command.

- **The login is scoped.** The script logs in as the broker's `mqtt_agent_username`, whose
  ACL (`k8s/roles/mosquitto/builder.py:acl`) lets it publish only to `zigbee2mqtt/+/set` and
  `zigbee2mqtt/bridge/request/#`, and read only `zigbee2mqtt/+` and
  `zigbee2mqtt/bridge/response/#`
  (`k8s/roles/mosquitto/tests/test_mosquitto_acl.py::test_the_agent_login_admits_each_topic_set_device_option_touches`,
  `k8s/roles/mosquitto/tests/test_mosquitto_acl.py::test_the_agent_login_cannot_forge_state_or_reach_other_trees`).
  Zigbee2MQTT and Home Assistant keep the shared login.
- **The script decrypts nothing.** The claude-code host component renders the login into
  `/etc/homelab/mqtt-agent.json`, owned by `claude` and readable by group `ubuntu`, on
  daniel-box and daniel-server
  (`hosts/lib/tests/host_baselines/test_claude_code_on_daniel_box.py::test_the_mqtt_login_ships_to_both_hosts_readable_by_claude_and_ubuntu_alone`,
  `scripts/z2m/tests/test_set_device_option.py::test_the_scoped_login_from_the_login_file_reaches_both_clients`).
- **Exit 64 with "cannot read the broker login"** means the host package has not rendered
  the file
  (`scripts/z2m/tests/test_set_device_option.py::test_an_unreadable_login_is_a_usage_error_and_publishes_nothing`).
  A session cannot render it, so report the host and stop; the operator's
  `sudo systemctl status homelab-secrets` names the failed output.
- **A friendly name containing `/` is outside the ACL**, because `+` matches one topic level.
  The broker drops that publish without an error, so the script ends with exit 2. Rename the
  device in the Z2M UI rather than widen the ACL.

**Important:** these settings live on the device / in Z2M's runtime state, **not** in git. A
**re-pair resets them**, so every setting you apply must be recorded (see step 3) to be
reproducible. (Contrast: automations/scenes/scripts ARE git-managed — use `ha-edit-automation`.)

## 1. Choose the setting

The judgement is here: which device (its Z2M friendly name — exact, spaces and all, e.g.
`Aqara FP300`, `Tap Dial`), which option, and which value. The option names are the ones Z2M
exposes for the device (HA shows them as `number`/`select` entities; the Z2M UI lists them
under the device's *Exposes* tab). The intended setting set for every bedroom device, each
marked deliberate or untuned, is the table in the *Zigbee device settings* section of
`k8s/roles/home-assistant/docs/lighting-and-presence.md`. After a re-pair, re-apply its rows in
order.

## 2. Apply and confirm

One script does the four steps — read the scoped broker login, subscribe to the device's
state topic, publish `{"<key>": <value>}` to `zigbee2mqtt/<device>/set`, compare the state Z2M
republishes against what was asked:

```bash
scripts/z2m/set_device_option.sh 'Aqara FP300' motion_sensitivity high
```

A Z2M per-device option, such as the Tap Dial's `availability` timeout, is not a device
setting: Z2M keeps it in `devices.yaml`. Pass `--options` first, and the script publishes to
`zigbee2mqtt/bridge/request/device/options` and confirms from the bridge's reply
(`scripts/z2m/tests/test_set_device_option.py::test_options_mode_sets_a_device_option_through_the_bridge`):

```bash
scripts/z2m/set_device_option.sh --options 'Tap Dial' availability '{"timeout":150}'
```

How often a device reports an attribute over Zigbee is neither: it is the device's reporting
configuration, and Z2M's `throttle` and `debounce` options only thin the MQTT publishes, not
the radio traffic. To change it, pass `--reporting`, with `<cluster>.<attribute>` as the key.
The script publishes to `zigbee2mqtt/bridge/request/device/reporting/configure` and confirms
from the bridge's echo
(`scripts/z2m/tests/test_set_device_option.py::test_reporting_mode_configures_an_attribute_through_the_bridge`).
A re-pair or a Z2M reconfigure puts the converter's default back:

```bash
scripts/z2m/set_device_option.sh --reporting 'Desk Surge Protector Strip' \
  haElectricalMeasurement.activePower \
  '{"endpoint":1,"minimum_report_interval":60,"maximum_report_interval":3600,"reportable_change":10}'
```

A value that parses as JSON is sent as JSON (`60`, `true`), a bare word as a string; to force
a string that looks like a number, quote it yourself (`'"60"'`)
(`scripts/z2m/tests/test_set_device_option.py::test_a_bare_word_is_sent_as_a_json_string`).
The script is a write, so expect a permission prompt.

Read the exit code, not just the output:

- `0` — the republished state carries the new value. Done
  (`scripts/z2m/tests/test_set_device_option.py::test_a_matching_readback_is_confirmed_and_a_number_is_sent_unquoted`).
- `1` — every message that named the key held a DIFFERENT value: rejected or coerced
  (`scripts/z2m/tests/test_set_device_option.py::test_a_different_readback_is_flagged`). The
  reason is in `kubectl -n homelab logs deploy/zigbee2mqtt --tail=40` (from daniel-box).
- `2` — no message named the key within the window
  (`scripts/z2m/tests/test_set_device_option.py::test_no_readback_is_unconfirmed_not_rejected`).
  Unconfirmed, not rejected: a battery
  device (FP300, Tap Dial) applies on its next check-in. Wake it, then re-run the same
  command; the second run's read-back is the confirmation.

If the setting changes what HA sees (e.g. presence hold behaviour), verify downstream with
`ha-edit-automation` step 5 — e.g. `probe.py ha state binary_sensor.aqara_fp300_presence`.

## 3. Record it (the part people forget)

Update the setting's row in the *Zigbee device settings* table of
`k8s/roles/home-assistant/docs/lighting-and-presence.md`: the value, status `deliberate`, and the
reason. The row is what survives a re-pair, and it tells the next person the value is intended
runtime state, not drift.

## Related
- **Rename a device:** different topic — `zigbee2mqtt/bridge/request/device/rename` with
  `{"from":"<old>","to":"<new>"}`. Renames ARE persisted by Z2M, in `devices.yaml` on its volume.
- **Network key** is PINNED in the Z2M config — never regenerate it (see the zigbee2mqtt role,
  `k8s/roles/zigbee2mqtt/templates/config/configuration.yaml.j2`).
