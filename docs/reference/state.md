---
generated_from: scripts/docs/reference/state.py
generated_at: 2027-01-01 18:17 UTC
generated_sha: cedfa70849
---

??? note "Generated page: how to change it"
    This page is rendered from this repository by `scripts/docs/reference/state.py`. Hand edits are
    overwritten by the next run, and a prek hook rejects them at commit time.
    To change what appears here, change the generator or the source it reads.


# State of the Lab

4 of 4 loops within cadence.

!!! warning "Status is a heuristic over the last recorded state"
    `late` means the loop's last recorded run is more than 2x its expected cadence old. `unreadable` means this generator could not reach the loop's state at all (wrong host, permission, or unparseable content) -- not that the loop is unhealthy. `never` means the state is reachable and simply has no run recorded yet.

| Loop | Last run | Age | Cadence | Status | Last outcome |
|---|---|---|---|---|---|
| renovate-agent | 2027-01-01T08:44:06+0000 | 9h33m | 1d | ok | session completed |
| docs-refresh | 2027-01-01T06:17:00+0000 | 12h | 12h | ok | generators: ok |
| longhorn-restore-drill | 2027-01-01T14:10:40+0000 | 4h6m | 12h | ok | PVC restore proven |
| etcd-restore-drill | 2027-01-01T02:45:02+0000 | 15h32m | 1d | ok | list-only restore proven (snapshot offbox-daniel-box-1798761603.zip) |
