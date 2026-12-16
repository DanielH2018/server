---
generated_from: scripts/docs/reference/state.py
generated_at: 2026-12-16 14:24 UTC
generated_sha: 180a00454
---

!!! warning "Generated file — do not edit"
    This page is rendered from this repository by `scripts/docs/reference/state.py`. Hand edits are
    overwritten by the next run, and a prek hook rejects them at commit time.
    To change what appears here, change the generator or the source it reads.


# State of the lab

5 of 5 loops within cadence.

!!! warning "Status is a heuristic over the last recorded state"
    `late` means the loop's last recorded run is more than 2x its expected cadence old. `unreadable` means this generator could not reach the loop's state at all (wrong host, permission, or unparseable content) -- not that the loop is unhealthy. `never` means the state is reachable and simply has no run recorded yet.

| Loop | Last run | Age | Cadence | Status | Last outcome |
|---|---|---|---|---|---|
| renovate-agent | 2026-12-16T12:05:18+0000 | 2h20m | 1d | ok | session completed |
| renovate-notify | 2026-12-16T13:03:33+0000 | 1h21m | 1d | ok | notified |
| docs-refresh | 2026-12-16T06:17:00+0000 | 8h8m | 12h | ok | generators: skipped |
| longhorn-restore-drill | 2026-12-16T04:10:55+0000 | 10h14m | 1d | ok | PVC restore proven |
| etcd-restore-drill | 2026-12-14T10:20:02+0000 | 2d4h | 7d | ok | list-only restore proven (snapshot offbox-daniel-box-1797206403.zip) |
