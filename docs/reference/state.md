---
generated_from: scripts/docs/reference/state.py
generated_at: 2026-12-11 06:17 UTC
generated_sha: 20bf2bf4c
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
| renovate-agent | 2026-12-10T12:03:47+0000 | 18h13m | 1d | ok | session completed |
| renovate-notify | 2026-12-10T13:03:15+0000 | 17h14m | 1d | ok | notified |
| docs-refresh | 2026-12-10T18:18:00+0000 | 11h59m | 12h | ok | generators: ok |
| longhorn-restore-drill | 2026-12-11T04:10:53+0000 | 2h6m | 1d | ok | PVC restore proven |
| etcd-restore-drill | 2026-12-07T10:20:06+0000 | 3d19h | 7d | ok | list-only restore proven (snapshot offbox-daniel-box-1796601602.zip) |
