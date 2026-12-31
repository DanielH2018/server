# After the First Deploy

The steps that no host package and no Flux apply can do on a new or rebuilt cluster. Each one
lives in an app's own database, and most of them **fail silently**: the container stays healthy
while the feature behind it does nothing.

To bring up the machine itself, follow [Adding a host](../deploy/host-packages.md#adding-a-host) for
a new one. For one that existed before, start at
[Pick your emergency](break-glass.md#pick-your-emergency) in Break Glass.

## Check what is still pending

Run this on daniel-box once Flux has applied the workloads, and again after each step:

```bash
uv run python scripts/diagnostics/postflight.py
```

It signs in with each stored credential as the real consumers do, and names each step that is
still pending. A service the cluster does not run reports SKIP.

## Seed the Sonarr, Radarr and Prowlarr API keys

configarr, monitor-bridge and autofix-bridge sign in with `sonarr_api_key`, `radarr_api_key` and
`prowlarr_api_key`, but a fresh app generates its own random key at its first start. Paste the
stored value into each app's Settings → General, or stop the container and write it into the
`<ApiKey>` of `config.xml`. Without this step each consumer gets a 401 from an app that reports
healthy.

## Onboard Home Assistant and mint its four tokens

Follow `k8s/roles/home-assistant/SETUP.md`, *One-time setup*, for the onboarding, the Marketplace
add-ons, the Zigbee pairing and the companion apps. Then mint four long-lived tokens under
Profile → Security:

- Under your own profile: `monitor_bridge_ha_token` and `claude_ha_token`. The first must belong
  to an administrator.
- Under a user named `readers`: `prometheus_ha_token` and `airflow_ha_token`. Add the user under
  Settings → People → Users with **Administrator** off and **Can only log in from the local
  network** on, and sign in as it from the LAN. Both consumers call Home Assistant from inside
  the cluster, which counts as local.

## Set up what lives outside the lab

[External Dependencies](../edge/external-dependencies.md) lists each setting at Cloudflare, the
router, Backblaze and UptimeRobot, and what breaks without it. The hand-created grey-cloud
`*.local.<domain>` record is one of them.

## Why these steps are not in the repo

Checked on 2026-07-30. Home Assistant's `/api/onboarding/users` can be driven by a script, but
minting a long-lived token cannot, and seeding `.storage/` by hand corrupts installs. Writing a
`config.xml` under a running app can break it without an error.
