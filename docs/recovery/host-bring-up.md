# Host Bring-Up Runbook

One-time, low-level steps to get a **new physical host** ready for this repo.
`hosts/bootstrap-host.sh` brings the host up, and a host's setup plane ships in its host
package. Day-to-day deploys, tooling (uv),
secrets (SOPS), and "adding a service" are documented in the repo-root
`README.md` and `CLAUDE.md`. This file covers the
OS/hardware steps around the script that those don't.

## 1. Reach the host over SSH

1. Generate an SSH key (for example <https://phoenixnap.com/kb/generate-ssh-key-windows-10>) and set
   a password on the new machine.

2. **WiFi (if no ethernet):** edit the file under `/etc/netplan/` (`ls` to find it):

   ```yaml
   wifis:
       wlan0:
           dhcp4: true
           optional: true
           access-points:
               "Wifi SSID":
                   password: your-wifi-password
   ```

   then `sudo netplan apply`, and find the host's IP with `ip a`.
3. Copy your public key to the host: `ssh-copy-id <user>@<host>`. It ships with OpenSSH on
   Linux/macOS and in Git Bash / WSL on Windows, and gets the `~/.ssh` permissions right on
   its own. Only if you're stuck in PowerShell with no `ssh-copy-id`:

   ```powershell
   type C:\Users\<username>\.ssh\id_rsa.pub | ssh <user>@<host> "mkdir -p ~/.ssh && touch ~/.ssh/authorized_keys && chmod -R go= ~/.ssh && cat >> ~/.ssh/authorized_keys"
   ```
4. SSH in with the key.

## 2. Clone the repo

```bash
git config --global user.name  "your_username"
git config --global user.email "your_email@example.com"
git config --global credential.helper store
git clone https://github.com/DanielH2018/server.git   # use a GitHub PAT as the password
```

Clone it to **`/home/<user>/server`, as the user named by `sys_user`** (`ubuntu`, in
`estate/vars.yml`). Both the path and the username are baked into role templates and
systemd units, such as the secret-rotation crons and AIDE's local config. A repo cloned elsewhere, or owned by a
differently named user, breaks those with no clear error.

Secrets are committed **encrypted** (SOPS/age), so the clone already contains
`secrets/secrets.yml` — there is no separate secrets-copy step. A new host never decrypts
that file; §5 below gives it a SOPS file of its own.

## 3. Install uv

`uv` runs the repo's Python tooling. The repo is a uv "virtual" project (`.python-version`
pins 3.14), so `uv run` self-provisions Python and the runtime from `uv.lock`.

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
source ~/.bashrc   # (or re-login) to pick up ~/.local/bin on PATH
```

## 4. Add the host to inventory

`hosts/<host>/vars.yml` describes each host to the renderer and the host
packages: one file is one inventory host, and a host without a file matches nothing. Before
touching SOPS:

1. Create `hosts/<host>/vars.yml` — copy
   `hosts/_example/vars.yml`, which lists every variable a
   new host can set with its default and why it matters. At minimum:
   - `server_ip` — the host's LAN IP (no default exists; every role that publishes a
     LAN-bound port or firewalls by IP needs it).
   - `compose_services: []` on a Docker host only, which its host package deploys. A k3s
     node drops the key, because the k3s services live in `k8s/services.yml` (see the
     repo-root `CLAUDE.md` → "Project Overview").
   - Any hardware capability flags the host's package reads — for example `has_igpu: true`
     only if the host has an Intel iGPU (§7; defaults to `false` in `hosts/vars.yml`).

## 5. Onboard the host to SOPS

A new host decrypts only its own file, `secrets/hosts/<host>.sops.yaml`, with the key
`hosts/bootstrap-host.sh` creates at its step 3. It never becomes a recipient of
`secrets/secrets.yml` or the cluster files, because any recipient of a file decrypts all of it.
Follow steps 2 to 4 of *Adding a host* in
[`docs/deploy/host-packages.md`](../deploy/host-packages.md#adding-a-host).

A rebuilt daniel-box is the one host that does join those files. *Re-keying a rebuilt
daniel-box*, under *The age keys* in
[`docs/recovery/break-glass.md`](break-glass.md#re-keying-a-rebuilt-daniel-box), has its steps.

## 6. Storage (server, as needed)

Extend the root LV to fill the disk (the partition name is likely different):

```bash
sudo lvm
lvextend -l +100%FREE /dev/ubuntu-vg/ubuntu-lv
exit
sudo resize2fs /dev/ubuntu-vg/ubuntu-lv
```

## 7. Intel iGPU GuC option (`has_igpu`)

Only needed on a host with an Intel iGPU. Set `has_igpu: true` in its `hosts/<host>/vars.yml`
(§4), and the host package writes `/etc/modprobe.d/i915.conf`
(`hosts/components/host-hardening/templates/i915.conf`), which turns on GuC. daniel-server is
the one such host.

The flag does not reach Jellyfin. Jellyfin is a cluster workload on `k8s_primary_node` and
transcodes on the GPU that the `dri-device-plugin` role advertises, with the node's
`render_gid` from its `vars.yml`. `k8s/roles/jellyfin/CLAUDE.md` has the wiring.

The package deliberately does **not** reboot for you — this is the machine running the whole homelab.
GuC only takes effect after a reboot, so do that when convenient, then confirm with
`ls /dev/dri` and `dmesg | grep -i guc`.

> This used to be a hand-run `echo … | sudo tee -a`, which appends a **duplicate** option
> line every time it's run — daniel-server's `i915.conf` still carries the line twice from
> exactly that. The package ships the whole file, so it holds the line once.

`enable_guc` is an i915 option, and the package gates the file on `has_igpu` alone. Set the
flag only on a host with an Intel GPU. i915 loads from the initramfs, so a change to the file
goes live only after `sudo update-initramfs -u` and a reboot.

If `/dev/dri/` is missing entirely the kernel has no i915 driver for this GPU, which needs
an OEM kernel matching **this host's Ubuntu release** plus a reboot. Don't copy
`linux-oem-22.04` from an older runbook onto a 24.04 host: there it's a transitional dummy
package (verified on daniel-server, where the generic 6.8 kernel already provides i915).

## 8. Install the host packages

`hosts/bootstrap-host.sh <hostname>` installs the host's packages. `docs/deploy/host-packages.md`
(*Rebuilding daniel-box*, *Rebuilding daniel-server*) orders the steps for a cluster node, and
the Pi runbook in `docs/recovery/break-glass.md` does the same for `daniel-pi`.

No playbook deploys a workload. Flux applies every k8s workload once it is bootstrapped; on a
rebuilt cluster, follow [Bootstrapping Flux on a rebuilt
cluster](../deploy/flux-deploy-plane.md#bootstrapping-flux-on-a-rebuilt-cluster). The Pi's services
ship in its host package.

**CrowdSec's bouncers need no manual registration.** Since slice-6 B2 the single LAPI runs in
the k3s cluster (`k8s/roles/crowdsec/`) and registers its one bouncer declaratively from the
`BOUNCER_KEY_*` env — `k8straefik`, the cluster edge's (the Docker edge and its
`dockertraefik` key retired at E7, 2026-08-13). Verify with
`kubectl -n homelab exec deploy/crowdsec -c crowdsec -- cscli bouncers list` on daniel-box (the
Docker container is an agent now and has no LAPI to ask). Rotation is `docs/deploy/secret-rotation.md`,
not a hand-run `cscli bouncers add`.

> **Adding a new service**, **secrets**, and **deploy flow** are documented once in the
> repo-root `CLAUDE.md` and `README.md` and the
> `new-container` skill — not duplicated here. **Backups** are Longhorn's since the
> 2026-08-10 consolidation (nightly PVC backups to B2 —
> `docs/archive/k3s-migration/backup-consolidation-longhorn.md`); kopia is retired and Docker-tier
> bind mounts are no longer backed up (the remaining Docker services hold regenerable or
> migrating state only).

Router port-forwarding, Cloudflare DNS and the other off-box prerequisites are in §9.

## 9. Post-deploy setup that no package or render can do

Flux applying the host's workloads green does **not** mean the host is done. The steps below live in each
app's own database, which no package or render writes. Most of them **fail silently** — the container
stays healthy while the feature behind it does nothing (the exception is Authelia, whose role
asserts up front and fails the deploy). Work top-down.

```bash
uv run python scripts/diagnostics/postflight.py   # exercises every item below against the live host
```

It authenticates with each SOPS credential exactly as the real consumers do, prints one line
per item, and exits non-zero naming what's still pending. A service this host doesn't run
reports SKIP. Run it once Flux has applied the host's workloads, and again after working through the list.

1. **Seed the *arr API keys.** `sonarr_api_key`, `radarr_api_key`, `prowlarr_api_key` and
   `jellyfin_api_key` in SOPS are what configarr, homepage, monitor-bridge and
   autofix-bridge authenticate with — but a fresh *arr generates its own random key on first
   start. Either paste the SOPS value into each app's Settings → General, or stop the
   container and write it into `config.xml`'s `<ApiKey>`. Skip this and every consumer 401s
   against a service that reports healthy.
2. **Home Assistant onboarding**, then mint four long-lived tokens (Profile → Security) for
   `monitor_bridge_ha_token`, `homepage_ha_token`, `prometheus_ha_token`, `claude_ha_token`.
   The rest of HA's one-time setup — HACS, Zigbee pairing, the `light.bedroom_lights` group,
   companion-app sensors — is in `k8s/roles/home-assistant/SETUP.md`.
3. **Authelia**, on a genuinely fresh install: generate the OIDC HMAC secret, client password
   hash and RSA key per the setup instructions in `k8s/roles/authelia/templates/config/configuration.yml.j2`
   (header comment explains fresh-install secrets) — the role asserts they exist. Note that
   OIDC configuration is live as of E7 (2026-08-13).
**Why these can't move into the repo** (checked 2026-07-30, so it doesn't get re-litigated):
Home Assistant's `/api/onboarding/users`
is drivable, but minting a long-lived token isn't, and seeding `.storage/` by hand corrupts
installs. The *arr keys are deliberately left manual: writing `config.xml` under a running
container is the kind of stateful surgery that silently breaks an app.
**Grafana is no longer on this list.** An initContainer on the Grafana pod runs `grafana cli
admin reset-admin-password` from the SOPS password before every start, and a password change
restarts the pod, so a rotation reaches the live admin user on the next deploy with no UI step.

External prerequisites, none of them IaC-managed: the Cloudflare DNS records (including the
hand-created grey-cloud `*.local.<domain>` wildcard that internal routing falls back on — the
`DECIDED` block in `k8s/roles/pihole/templates/config/pihole-dnsmasq.conf.j2` says why),
router port-forwards for Traefik, both WireGuard endpoints and Valheim, a Backblaze B2 bucket
for the Longhorn backup plane (kopia retired 2026-08-13), and the off-box UptimeRobot
dead-man's-switch. [External dependencies](../edge/external-dependencies.md) lists each
setting and what breaks without it.
Rebuilding rather than bringing up a new host? Follow
[`docs/recovery/longhorn-disaster-recovery.md`](longhorn-disaster-recovery.md), the current
runbook. `docs/archive/kopia-disaster-recovery.md` describes the RETIRED plane and survives only as
history — do not follow it.

## Not bring-up, moved out of this file

- **journald** log level and disk cap ship in the host package (the drop-in at
  `/etc/systemd/journald.conf.d/50-homelab.conf`) — nothing to do by hand.
- **LaTeX editing in code-server:**
  `k8s/roles/code-server/CLAUDE.md`.
- **Email-to-RSS** (the Cloudflare Worker, deployed from its own repository's CI):
  [`docs/services/email-to-rss.md`](../services/email-to-rss.md).
