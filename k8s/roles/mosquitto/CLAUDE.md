# mosquitto — the MQTT broker for zigbee2mqtt and Home Assistant

Eclipse Mosquitto (the image key in `k8s/roles/mosquitto/defaults/main.yml`), the broker every
Zigbee device event crosses on its way to Home Assistant. No web UI, no route — infra role.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=mosquitto` gates the rollout
- **Image:** `eclipse-mosquitto` (`mosquitto_k8s_image`)
- **Route:** none (its builder writes no `ingressroute.yaml`)
- **Claim:** `mosquitto-data` (no backup (StorageClass longhorn-nobackup))
<!-- /generated_from -->

- The zigbee2mqtt Kustomization depends on this one. The Deployment is `Recreate`, so a change that
  rolls it drops every MQTT client briefly. `mosquitto-data` is on `longhorn-nobackup`, and the
  role declares no snapshot claim, so the tag renders no `-snapshot` Job.
- **Its checks.** `secret.py set` refuses a hash that holds a colon (below). Observability
  probes port 1883 at `critical`, and the soak reads that alert on every revision.
- **Must deploy before `zigbee2mqtt`** — z2m resolves the broker by bare Service name. The edge is
  `depends_on: [mosquitto]` on zigbee2mqtt's `containers_list` entry, pinned by
  `tests/deploy/test_k8s_toposort.py::test_documented_pairwise_ordering_survives_an_adversarial_list`.
- **LAN address, on its way out:** a MetalLB LoadBalancer Service pinned to `mqtt_k8s_vip`. No client
  uses it. It goes in a deploy of its own, after the deploy that moves its probe to the Service name.
- **The one client outside the cluster** is `scripts/z2m/set_device_option.sh`, the
  `z2m-device-setting` skill's publisher, which reads the ClusterIP with `kubectl` and runs on
  daniel-box alone. The NetworkPolicy admits the cni0 gateway addresses and three pod labels, so it
  refuses the script on daniel-server and any device on the LAN.
- **Persists:** `mosquitto-data` (`longhorn-nobackup`, 1Gi) — retained messages and QoS session
  state only, which the three known clients republish on reconnect; nothing worth a B2
  transaction.
- **Secrets:** two logins, each a username and a hash in SOPS: `mqtt_username` with
  `mqtt_password_hash`, and `mqtt_agent_username` with `mqtt_agent_password_hash`. The builder
  renders both into a password file, beside the broker config and the ACL, in one Secret.
  **A stored hash carries no `user:` prefix.** The builder writes each line as the username,
  a colon and the hash, with no transform on the hash, so a stored `mosquitto_passwd` line
  would render `user:user:$7$...` and fail that login.
  `scripts/secrets_mgmt/value_rules.py:refusals` refuses either hash when it holds a colon, so
  `secret.py set` writes nothing, and names the key without the value.
- **The ACL denies every topic a user's block does not name.**
  `k8s/roles/mosquitto/builder.py:acl` gives the shared login `readwrite #`, which
  zigbee2mqtt and Home Assistant use. It gives the agent login only what
  `scripts/z2m/set_device_option.sh` needs: write to a device's `/set` and to
  `zigbee2mqtt/bridge/request/#`, and read of device state and
  `zigbee2mqtt/bridge/response/#`. A new MQTT client needs its own block, or the broker
  drops its traffic while every pod stays Ready
  (`k8s/roles/mosquitto/tests/test_mosquitto_acl.py::test_the_shared_login_keeps_every_topic_and_the_broker_reads_the_acl`).
  The claude-code host component renders the agent's password into
  `/etc/homelab/mqtt-agent.json` on daniel-box and daniel-server, so a Claude session on
  daniel-box runs the script without decrypting a secret's file.
- **Why `Recreate` + its own PVC matters for the denylist:** a bad image swap can migrate
  broker state before the gate observes a fault.

## Editing

- Broker/password config: `k8s/roles/mosquitto/builder.py:config_secret`. Each login's topics:
  `k8s/roles/mosquitto/builder.py:acl`.
