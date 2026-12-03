# `hosts/components/backprop`

## Autonomous-role contract (the timer files findings with no human in the loop)

- **Scope / exclusions:** the findings register only. A run opens, touches or files a
  regression finding for an alert that fired and cleared past its weekly episode budget, through
  `scripts/dev/findings.py`. It also posts one comment on a fixed finding it filed, once a
  whole week after the fix shows the alert stayed under budget. It writes no code, closes no
  issue, changes no label it did not
  file, and writes nothing under the checkout. A finding about `authelia` or `crowdsec` is
  filed `--manual`, so fan-out never claims it. `docs/claude/review/production-backprop.md` has the budgets
  and the decision table.
- **Mode (explicit and reversible):** the timer's enable link in this package arms it.
  Dropping the link from a package version, or reverting this component, stops the timer on the
  install that drops it, and `systemctl stop homelab-backprop.timer` stops it until the next
  install. Running `backprop.py alerts` without `--file-findings` is a dry run that writes
  nothing.
- **Authoritative sources:** Prometheus' `ALERTS` over the last 7 days, read through the
  `probe.py alerts` episode code, and the register's search results for each alert's name.
- **Abort valves:** at most three register writes per run (`--limit`) and at most 24 register
  reads per run (`scripts/dev/backprop_lib/register.py:MAX_LOOKUPS`), of which one signal may
  spend at most ten on its gaps (`scripts/dev/backprop_lib/register.py:SIGNAL_LOOKUPS`). An
  alert firing now is never filed. A finding the operator closed as not planned, accepted or
  refuted silences every alert its title covers. The updater's hold stops every package install after a failed reconcile until
  `--clear-hold`.
- **Required evidence, every run:** the count line `alerts: <n> alert(s) over their weekly
  episode budget, last 7d; ...` in the journal under `backprop`, one row per gap with its
  action, and one line per write naming the issue it created, touched or commented on. A failed
  run exits non-zero, and OnFailure= pages Discord through homelab-alert. Exit 75 means Prometheus could not be read.
- **Next-run review:** a page names homelab-backprop.service. Read `journalctl -t backprop`. A
  `findings.py history` line means gh or GitHub failed. Exit 75 means the Prometheus route did
  not answer, which `probe.py targets` and `probe.py alerts` confirm. To review what the loop
  filed, run `findings.py history backprop`, and close a wrong finding as refuted so the next
  run skips it.

ENFORCED: hosts/lib/tests/components/test_backprop_component.py, which renders the package and
holds the unit, the timer, its enable link and this contract.
