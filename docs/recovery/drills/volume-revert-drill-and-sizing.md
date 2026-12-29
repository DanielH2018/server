# Volume Revert Timing

`scripts/backup/volume_revert.py` reverts a service's Longhorn volumes to a snapshot. Its module
docstring holds the caller contract and the sequence. This page holds the hand recovery for a run
that stops partway, the rules the attach and the detach rest on, and the reason for the script's
two time limits.

## Hand-recovery after a partial revert

A multi-claim revert is not atomic: `tft-assistant` (`tft-assistant-data`,
`tft-assistant-keep`) holds two claims, each claim reverts
separately, and a failure on the second stops the script with the first already reverted. The script
stops with the workload at zero replicas and possibly one volume still attached in maintenance
mode. The error line starts with the claim it stopped on, and each claim that finished has a
`<claim>: reverted to <snapshot>` line above it. Then:

1. `kubectl -n longhorn-system get volumes.longhorn.io <vol> -o jsonpath='{.status.state}{"|"}{.spec.disableFrontend}'`
   for each of the service's volumes.
2. Any volume still attached with `disableFrontend: true` needs
   `POST {api}/v1/volumes/<vol>?action=detach {}` against **this node's own** longhorn-manager
   pod IP — the ClusterIP is a coin flip, see `scripts/renderer/template_filters/longhorn_manager.py`.
3. Decide per claim whether to finish the revert or to accept the volumes as they are. Reverting
   the remaining claims by hand is the same sequence the script runs.
4. Resume the service's Kustomizations to bring it back up. No local script applies a k8s
   workload. The apply that restores `replicas: 1` is Flux
   reconciling `<s>` after the operator resumes it, `<s>-snapshot` first. Branch 1 of *The revert
   runbook* in `docs/recovery/drills/volume-snapshot-drills.md` owns the whole order (suspend, revert, reset
   `prod`, resume) and the resume command.

**A timeout is not proof the revert did not happen.** The script's `API_TIMEOUT_S` bounds the
client, not the server: a `snapshotRevert` that timed out may still have been performed. Read the
volume's snapshot chain before retrying rather than assuming nothing changed — a revert applied
twice to the same snapshot is harmless, but a revert applied to a volume that already moved on is
not what the operator thinks they are doing.

A successful revert leaves nothing to clean up. The drill measured `spec.disableFrontend: false`
on the volume after the normal scale-up that follows a revert: the flag lives on the attachment
ticket, the ticket the script creates is removed by its own detach, and the pod's own attach
afterwards is an ordinary one. A **failed** revert can leave the flag set, because the detach is
the last step.

## A revert needs maintenance mode

These facts come from longhorn-manager v1.12.1. The cluster ran v1.13.1 on 2026-12-29.

- **A revert needs the volume attached with `disableFrontend`.** Longhorn answers 500 to a revert
  on a volume with its frontend enabled, and on a detached one.
- **The attach and the detach both omit `attachmentID`.** Longhorn stores the attachment ticket
  under that key, and the detach deletes the ticket under it and ignores `hostId`. An
  `attachmentID` on the attach alone would make the detach delete nothing and still return HTTP
  200, which leaves the volume attached with its frontend disabled.
- **The wait for `detached` is the only check that the detach worked.** Never swallow its failure.
- **A 200 from `snapshotRevert` means the engine performed the revert**, so no state check follows
  it.
- **The Longhorn API answers only from the node-local manager pod.** The longhorn-manager
  NetworkPolicy admits only pod selectors, so host traffic reaches no other.

## Why the time limits are 90s and 30s

`STATE_TIMEOUT_S` bounds each wait for a volume state, and `API_TIMEOUT_S` bounds each API call.
The 2026-08-21 drill set both:

- The worst wait for a state was **40.80s**, a detach after a revert. A detach that follows a
  scale-down is mostly the pod's `terminationGracePeriodSeconds` of **30s**. 90s is about 2.2
  times the worst wait.
- No API call took more than 0.41s. 30s is about 70 times that. The calls update CRs and return
  without waiting for the state change.

One claim's worst case is 360s. The drill used a 1Gi volume, so a larger volume is unmeasured.

## History

The 2026-08-21 drill ran this sequence against `speedtest-config` through the Ansible-era role
`k8s/volume-revert`, and marker files proved the data moved. The 2026-11-08 drill passed through
`volume_revert.py`, and the role was deleted after it. No test in this repo drives the sequence
against a real Longhorn volume, so those drills are the proof.
