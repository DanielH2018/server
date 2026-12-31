# `hosts/components/k3s-host-checks`

## Autonomous-role contract (timers that read the cluster and report, with no human in the loop)

- **Scope / exclusions:** each check reads and reports. None changes the cluster, and one timer
  changes a backup store. `homelab-b2-retention` (`scripts/backup/b2_extend_retention.py`)
  sets the governance retention of every current Longhorn object in the B2 weekly bucket, which
  has no default retention, so the sweep is the only thing that locks an object. It never
  shortens a retention and never deletes. It is blocked while the bucket's file lock is off or
  unreadable, or while the key lacks `writeFileRetentions`. A bucket default retention or a key
  holding `bypassGovernance` also fails the run, after it has locked the objects (ADR-0041).
  `etcd-token-drift.sh` compares the cluster token with the operator's stamp and writes neither.
  The two reapers delete stranded objects, operator-invoked and dry-run by default. Scheduling
  either is out of contract, and they run from the checkout, so this component ships nothing of
  theirs (tests/longhorn/test_longhorn_reap_never_scheduled.py).
- **Mode (explicit and reversible):** each timer's enable link arms it. Dropping the component stops
  the timers on the install that drops it. `k3s_etcd_restore_drill_armed` arms the weekly drill, which runs
  `--list-only` here. `systemctl stop <timer>` stops one until the next install.
- **Authoritative sources:** the Longhorn objects through the read-only kubeconfig, the journal, the
  installed etcd drop-in, the root filesystem, the cluster token file, and for the retention sweep
  the B2 bucket's Object Lock setting and its listing.
- **Abort valves:** the boot grace in the two */10 checks, and the reader's own per-call deadlines.
  The retention sweep's valve is the key: a key without `writeFileRetentions` blocks it.
- **Required evidence, every run:** a check textfile that a Prometheus rule reads. The disk, token
  and Longhorn backup checks also send a Healthchecks.io ping. The etcd drill and the retention
  sweep send none, and the sweep writes its textfile only on a run that exits 0. `systemd-units-check` starts a failed run
  again once, `SystemdUnitsFailed` reports one that stays failed, and `CheckNotReporting` pages a
  sweep that stopped.
- **Next-run review:** read `journalctl -t b2-retention` before widening the sweep's scope.

ENFORCED: hosts/lib/tests/host_baselines/test_box_k3s_host_half.py, and the tests in this component's `tests/`.
