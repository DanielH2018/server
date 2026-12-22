# `hosts/components/k3s-host-checks`

## Autonomous-role contract (timers that read the cluster and report, with no human in the loop)

- **Scope / exclusions:** each check reads and reports. None changes the cluster, and one timer
  changes a backup store. `homelab-b2-retention` (`scripts/backup/b2_extend_retention.py`)
  sets the governance retention of every current Longhorn object in the B2 weekly bucket, which
  has no default retention, so the sweep is the only thing that locks an object. It never
  shortens a retention and never deletes. It declines while the bucket's file lock is off, and
  is blocked while the key lacks `writeFileRetentions` (ADR-0041).
  `etcd-token-drift.sh` compares the cluster token with the operator's stamp and writes neither.
  The two reapers delete stranded objects, operator-invoked and dry-run by default. Scheduling
  either is out of contract, and they run from the checkout, so this component ships nothing of
  theirs (tests/longhorn/test_longhorn_reap_never_scheduled.py).
- **Mode (explicit and reversible):** each timer's enable link arms it. Dropping the component stops
  the timers on the install that drops it. `k3s_etcd_restore_drill_armed` arms the weekly drill and the unit that seeds its first verdict,
  which runs `--list-only` here. `systemctl stop <timer>` stops one until the next install.
- **Authoritative sources:** the Longhorn objects through the read-only kubeconfig, the journal, the
  installed etcd drop-in, the root filesystem, the cluster token file, and for the retention sweep
  the B2 bucket's Object Lock setting and its listing.
- **Abort valves:** the boot grace in the two */10 checks, and the reader's own per-call deadlines.
  The retention sweep's valve is the key: a key without `writeFileRetentions` blocks it.
- **Required evidence, every run:** a check textfile that a Prometheus rule reads, and a
  Healthchecks.io ping. The retention sweep is the exception: it only touches a fire stamp. Checks 9 and 10 parse the text of its journal line, so a change to that
  text edits the parser in the same change;
  `docs/hosts/k3s-node-plane-crons-and-incidents.md` names the regex and the file.
- **Next-run review:** read `journalctl -t b2-retention` before widening the sweep's scope.

ENFORCED: hosts/lib/tests/host_baselines/test_box_k3s_host_half.py, and the tests in this component's `tests/`.
