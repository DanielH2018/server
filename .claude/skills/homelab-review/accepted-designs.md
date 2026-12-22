# Accepted designs the reviewer agents must not re-flag

The design facts the reviewer agents share, in one place. A reviewer reads its domain's section here
before it flags anything, alongside the *Settled findings* register in
`docs/reference/backlog.md`, which the docs-refresh cron renders from `findings.py`'s
`--accepted` and `--refuted` closes.

An entry here is a prior, not a verdict: contradict one with new evidence at a cited symbol
and name the entry you are contradicting. Each entry is also a candidate for the smaller
durable owner CLAUDE.md's *Review & Findings* names: a `# DECIDED:` marker at the line
that makes the trade-off. When an entry moves there, delete it here.

## container

- qBittorrent must bind to `wg0`; its TCP healthcheck blind spot is known.
- configarr's Anime profile scope is deliberately minimal: only 2 local custom formats are
  managed, and the 52 bespoke ones are untouched.
- meili stays pinned until karakeep bumps its own pin.
- The LSIO "unable to set CAP_SETFCAP" warning is cosmetic.
- A doubled `$$` in a compose `healthcheck` or `command` is CORRECT (Compose `$` escaping),
  not a bug.

## cicd

- Discord urllib POSTs need a User-Agent; already fixed, so the rule applies only to a NEW
  direct-urllib POST.
- The Renovate LSIO regex rejects dev and legacy tags on purpose; silence is not up-to-date.
- The critical tier is PINNED, not auto-updated.
- A k8s `repo:latest@sha256:` pin is digest-pinned and Renovate-tracked, not drift. The
  k8s-defaults manager captures the digest, and the "Digest bumps on the k8s plane" rule
  automerges each bump. `tests/deploy/test_channel_tag_digest_pins_stay_off_autodeploy.py`
  keeps the expensive services off auto-deploy.
- meili stays pinned until karakeep bumps its own pin.

## network

- The CrowdSec trusted-remote whitelist is intentional.
- Game servers run without Authelia.
- Jellyfin runs without Authelia because it has its own user auth.
- The Longhorn volume tier with no backup is deliberate.

## backup-observability

- The offsite is two targets: Cloudflare R2 for the daily tier and Backblaze B2 for the
  weekly one (`docs/adr/0007-backup-tiering-r2-daily-b2-weekly.md`).
- The no-backup volume tier is deliberate: TSDBs, crowdsec-db, and
  valheim's SteamCMD install volume are re-downloadable, while valheim's *world* volume IS
  backed up. `docs/adr/background/longhorn-backup-tiering.md` is the tiering doc.
- A producer that stops reporting pages through a deadman, not a heartbeat tile: each
  textfile check's `<Check>NotReporting` rule, `HostCheckOverdue` as the catch-all, and
  `BridgeCheckStale` for a monitor-bridge row (ADR 0026). Do not propose a separate uptime
  monitor. A unit that fails, rather than stops reporting, pages through `SystemdUnitsFailed`,
  which counts every failed system unit on each host.
- The Pi is monitored through Prometheus: `PiHostDown` and `PiPortDead` in
  `extra-probes.yaml`, and the Pi pressure rules in `hosts.yaml`, all reading the `node-pi`
  and `blackbox-pi-ports` jobs. The disk and memory rules in `hosts.yaml` name daniel-box and
  daniel-server as literals. Do NOT add the Pi to them; its pressure rules cover it.
