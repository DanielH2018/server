# nut — NUT primary (upsd + driver + upsmon), in-cluster

Pinned to daniel-server — the APC UPS is USB-attached there;
the pin is physical and never unwinds (`k8s/roles/nut/builder.py:deployment`).

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=nut` gates the rollout
- **Image:** `ghcr.io/danielh2018/nut` (built here)
- **Route:** none (its builder writes no `ingressroute.yaml`)
- **Claims:** none (no PVC)
<!-- /generated_from -->

- **Flux's render pulls `ghcr.io/danielh2018/nut:<content tag>`**, with `imagePullPolicy:
  IfNotPresent`, and the *Image* line above names that repository. The image is built from
  `templates/Dockerfile.j2` (debian:bookworm-slim + nut). Config is **not** baked in, because
  the image is public on GHCR and `upsd.users` carries passwords. It mounts from the
  `nut-config` Secret, and the entrypoint stages it to `/etc/nut`.
- **Pull path:** each node's containerd asks zot first, through its `registries.yaml` entry
  for ghcr.io, and then ghcr.io itself. Under `IfNotPresent`, a restart uses the image the
  last rollout pulled. GHCR or zot is needed only for a new content tag, or after kubelet's
  image garbage collection removed the image. zot holds every digest the cluster runs under a
  `keep-` tag, so a cold pull succeeds during a WAN outage. The image is
  41.65 MB in four layers. On 2026-10-18 its largest layer (28.2 MB) pulled at 0.36-0.45 MB/s
  from GHCR or through a cold mirror, and in 0.4 s from a warm one. A cold pull of the whole
  image takes about two minutes, well inside Flux's default 600s `timeout`.
- **The role also renders `nut-ghcr-mirror-probe`**, a ConfigMap holding the repository and
  content tag node-exporter's `ghcr-mirror-pull` sidecar GETs through each node's mirror.
  Only this role's render sees its own tag. No nut pod names the ConfigMap, so it
  adds nothing to the restart checksum the renderer stamps on nut.
- The Deployment is `Recreate`, so every roll stops upsd for the container start, plus a pull when
  the content tag moved. That gap is time without power-cut shutdown coverage.
- **`promote` builds the image, not `k8s/image-builder`.** The renderer writes the build
  context to `DIR/images/nut/` and its content tag to `DIR/images/tags.json`, and the
  Deployment's ref reads the same tag. promote's `images` job builds each image no
  signed bundle records and pushes it to GHCR (`scripts/deploy_tools/ci_images.py`). So a merged edit to
  `files/entrypoint.sh`, `files/upssched-cmd` or `templates/Dockerfile.j2` moves the content
  tag, and the next promotion builds the image and rolls the pod.
- **Its image build and rollout.** Promote's `images` job builds the image, and the
  Deployment's ref reads the GHCR tag. The renderer stamps the restart
  checksum on the Deployment, and the Kustomization's `wait` holds the rollout. Its builder's `PRUNE_LABEL = False` keeps the `homelab/role` label off nut's
  objects in the render. Flux's own `prune: true` tracks them by the Kustomization's inventory,
  so it needs no label.
- **Exposure:** hostPort `127.0.0.1:3493` (host secondary upsmon) + ClusterIP Service
  `nut:3493` (peanut web UI, Home Assistant's NUT integration).
- **privileged: true** — k8s has no compose `devices:` equivalent; a hostPath'd
  `/dev/bus/usb` is refused by a non-privileged device cgroup. See `k8s/roles/nut/builder.py:deployment`
  for the containment reasoning; a USB device plugin is the noted unprivileged follow-up.
- **The UPS driver runs as root** (`user = root` in `templates/config/ups.conf.j2`), so opening
  the UPS does not depend on the mode of the host's device node. upsd still runs as `nut`. The
  driver gives its socket to the `nut` group, which is how upsd connects to it.

## Two-tier shutdown

The pod's upsmon (primary) only **raises FSD** — it cannot power off the node. Each HOST
runs `nut-client` with a `secondary`-mode upsmon (the `nut-secondary` component of the host's
package) watching the same upsd; it performs the real `systemctl poweroff`. It passes
`--check-inhibitors=no`, so a package install's block inhibitor cannot refuse the poweroff.
kubelet's delay inhibitor still applies, so the pods stop in order.
Sequence: 480 s on battery (upssched runs `upsmon -c fsd`), or a low battery while on battery
(upsmon's own rule) → the pod's upsmon raises FSD → every armed host secondary powers off.

**Both nodes are armed.** daniel-server reaches upsd over the pod's
`127.0.0.1:3493` hostPort; daniel-box crosses nodes to the Service's pinned ClusterIP
(`nut_k8s_cluster_ip` in `estate/vars.yml`). An unarmed daniel-box would run to
battery end and lose power mid-write with etcd, the Longhorn primary replicas, Traefik and LAN
DNS on it.

**The UPS chain only powers off.** When mains returns before the battery is empty, the outlets
never drop and the hosts stay off. daniel-pi0 wakes them (`hosts/components/pi-power-wake/`). It
counts an outage only when a host still answers 4 minutes in, so
`k8s/roles/nut/defaults/main.yml:nut_onbatt_shutdown_delay` cannot go below 5 minutes
(`hosts/lib/tests/components/test_pi_power_wake_component.py::test_a_host_still_answers_when_the_outage_is_old_enough_to_count`).

### Why the two poweroffs are not staggered

The pod's primary upsmon has a `logger` no-op `SHUTDOWNCMD`, so its `HOSTSYNC` gates nothing —
both real poweroffs come from peer secondaries that never coordinate with each other. The
apparent hazard is that daniel-server hosts the upsd pod, so its poweroff removes the very
service daniel-box is watching. It does not bite: a secondary needs upsd only to **observe**
FSD, not to complete `SHUTDOWNCMD`, and both hosts observe it within one `POLLFREQALERT`
(5 s) of the pod's `upsmon -c fsd` — far ahead of daniel-server's poweroff reaching
containerd. Staggering by `FINALDELAY` would additionally rest on that setting applying in
secondary mode, which `upsmon.conf(5)` documents for **primary** mode only. Hence the
`# DECIDED:` marker at `FINALDELAY` in `hosts/components/nut-secondary/templates/host-upsmon.conf.j2`.

### When upsd goes away

A restart of the nut pod drops both hosts' connection to upsd. Each host's upsmon then judges the
UPS by its last known status (`is_ups_critical()` in NUT 2.8.4's `clients/upsmon.c`):

| Last status | With this config | With upsmon's defaults |
|---|---|---|
| `OL` | stays up | stays up |
| `OB` | powers off within about 20 s (`DEADTIME` and `HOSTSYNC`, 15 s each, run together) | the same |
| `ALARM`, such as a worn battery | stays up (`ALARMCRITICAL 0`) | powers off at once |
| `OFF` | stays up (`OFFDURATION -1`) | powers off at once |
| `CAL`, `BYPASS` | powers off at once | the same; upsmon has no setting for it |

On 2026-12-24 the packaged upsmon 2.8.4 ran against a fake upsd that reported a status and then
vanished. It confirmed every row except the last, which is read from the source.

- **`CAL` and `BYPASS` need no handling while the pod runs NUT 2.8.0.** That version's
  `drivers/apc-hid.c` maps no variable to either flag, so `usbhid-ups` cannot report them for this
  UPS. Check the mapping again when the image's NUT version moves.
- **The pod's own upsmon needs neither setting at 2.8.0**, because that version has no
  lost-connection rule. From 2.8.1 it has one, and `ALARM` joins it in 2.8.3. The pod's upsmon
  is the primary, so there the rule would raise FSD for both hosts. An image that moves past 2.8.0
  therefore needs `OFFDURATION -1` in `templates/config/upsmon.conf.j2`, and `ALARMCRITICAL 0` from
  2.8.3.

### Timer vs. safety net

`nut_onbatt_shutdown_delay` (480 s, `defaults/main.yml`) decides how long a blip is ridden out
before a planned stop. The end of the battery is a *different* trigger: upsmon raises FSD by
itself once the driver reports on battery (OB) and low battery (LB) together. LB with mains on,
such as on a battery that is recharging, raises nothing.

`templates/config/ups.conf.j2` sets what LB means. `ignorelb` makes the driver drop the UPS's own
low-battery flags and set LB when `battery.runtime` is under 270 s, or `battery.charge` is under
the UPS's `battery.charge.low` of 10.

- The driver keeps `override.battery.runtime.low` in its own state and writes nothing to the UPS.
  `upsc` shows 270, and an `upsrw` of that variable is refused.
- `ignorelb` also drops the UPS's shutdown-imminent and runtime-limit-expired flags as LB
  triggers. A shutdown-imminent flag still shows as an `ALARM`, which raises no FSD here.
- The driver can read `battery.runtime` up to 30 s late, so an FSD can leave only 240 s. The
  value must stay at or above 261, which is the 231 s stop reserve below plus those 30 s, and at
  or under 285, or low battery could beat the 480 s timer.
- A second cut on a part-full battery therefore stops the nodes earlier. A node that stops in the
  first 4 minutes of a cut is not woken by daniel-pi0.

The lowest runtime the UPS reported in the 23 days to 2026-12-25 was 765 s, so 480 leaves 285 s
for the poweroffs. The slowest poweroff on record took about 184 s, and the unmounts and the
UPS signalling add up to 47 s. `hosts/tests/host_config/test_nut_host_secondary.py` asserts
the delay stays inside that band while a host beyond `ups_host` is armed. It also holds
`UPSRuntimeLow` at or above the delay plus those 231 s, so raise that alert with the delay.

**Pinned ClusterIP.** The Service pins `spec.clusterIP`, because daniel-box's package
renders the address literally into `upsmon.conf`. A Service recreate keeps the address. Both
read `estate/vars.yml:nut_k8s_cluster_ip`.

**Manual shutdown drill (operator-only).** It powers both nodes off, so have
console access to each: `kubectl -n homelab exec deploy/nut -- upsmon -c fsd` → host poweroff
within ~15 s (HOSTSYNC).

**A watchdog re-proves the link.** `hosts/components/nut-secondary/templates/ups-secondary-health.sh.j2`
checks it every 10 minutes, from the persisted
`/var/lib/homelab-secrets/etc/nut/upsmon.conf`, on **every** armed host (daniel-box and
`ups_host`/daniel-server both). A `homelab-ups-watchdog.timer` runs it. Each host writes its
own `ups-secondary-health.prom` textfile, which Prometheus labels with the host's origin, and
`CheckFailed` and `CheckNotReporting` read each host's series
apart, so one host's `up` cannot mask the other's `down`.

**Arming the watchdog on a new host needs no ordering.** The host's package adds the check to the
list both rules read, so the change needs no rule of its own.

## Editing

- Manifests: `k8s/roles/nut/builder.py` (`docs/deploy/homelab-render.md`, *A role's builder*).
- Config: `templates/config/*.j2`, one payload template per file of `/etc/nut`. The builder
  puts all six in the `nut-config` Secret.
- Host half, one owner: the `nut-secondary` component (`hosts/components/nut-secondary/`) in
  `homelab-daniel-server` and `homelab-daniel-box`. It ships the APC udev rule (also on daniel-box,
  where no UPS matches it), the `nut-monitor` drop-in that points
  upsmon at the rendered `/var/lib/homelab-secrets/etc/nut/upsmon.conf`, and the
  `homelab-ups-watchdog` timer. Edit the component, and the host picks the change up through
  `homelab-updater`. The component holds the templates and defaults it renders
  (`hosts/components/nut-secondary/{templates,defaults}/`).
