---
generated_from: scripts/docs/reference/state.py
generated_at: 2026-12-17 18:17 UTC
generated_sha: ba14d5850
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
| renovate-agent | 2026-12-17T12:05:45+0000 | 6h11m | 1d | ok | session completed |
| renovate-notify | 2026-12-17T13:02:46+0000 | 5h14m | 1d | ok | notified |
| docs-refresh | 2026-12-17T06:19:00+0000 | 11h58m | 12h | ok | generators: ok |
| longhorn-restore-drill | 2026-12-17T04:10:41+0000 | 14h6m | 1d | ok | PVC restore proven |
| etcd-restore-drill | 2026-12-14T10:20:02+0000 | 3d7h | 7d | ok | list-only restore proven (snapshot offbox-daniel-box-1797206403.zip) |
