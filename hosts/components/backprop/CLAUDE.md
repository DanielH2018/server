# `hosts/components/backprop`

## Autonomous-role contract (the timer files findings with no human in the loop)

- **Scope / exclusions:** the findings register only. A run reads each signal
  `scripts/dev/backprop.py` lists, and opens, touches or files a regression finding for each
  subject that recurred past its weekly budget, through `scripts/dev/findings.py`. It also
  posts one comment on a fixed alert finding it filed, once a whole week after the fix shows
  the alert stayed under budget. It writes no code, closes no issue, changes no label it did
  not file, and writes nothing under the checkout. A finding about `authelia` or `crowdsec` is
  filed `--reserve`, so fan-out never claims it. A log alert on a security event
  (`scripts/dev/backprop_lib/alert_signal.py:UNFILED_ALERTS`) is never filed. `docs/claude/review/production-backprop.md`
  has each signal's budget and the decision table.
- **Mode (explicit and reversible):** the timer's enable link in this package arms it.
  Dropping the link from a package version, or reverting this component, stops the timer on
  the install that drops it, and `systemctl stop homelab-backprop.timer` stops it until the
  next install. Running `backprop.py all` without `--file-findings` is a dry run that writes
  nothing.
- **Authoritative sources:** the `alerts` signal reads the firing alerts Prometheus
  holds, metric and log rules alike, over the last 7 days through the `probe.py alerts` episode code. The `landings` signal reads each PR's
  newest landing record on daniel-box and, over ssh, daniel-server, through `probe.py
  landing-verdicts`. The `sweep` signal reads the nightly sweep's check-run annotations through
  `gh api`. The `hooks` signal reads Claude Code's hook events in the telemetry Loki through
  `otelq`, and the `autofix` signal reads autofix-bridge's action lines in the homelab Loki.
  The `triage` signal reads the triage poller's `homelab_triage_unrouted_falls_total` counter
  from Prometheus. Every signal reads the register's search results for each subject's name, and the `hooks`
  signal files to the dotfiles register.
- **Abort valves:** at most three register writes per signal (`--limit`), new findings before
  touches (`scripts/dev/backprop_lib/register.py:carry_out`), and at most 24
  register reads per run (`scripts/dev/backprop_lib/register.py:MAX_LOOKUPS`), of which one
  signal may spend at most ten on its gaps
  (`scripts/dev/backprop_lib/register.py:SIGNAL_LOOKUPS`). An alert firing now is never
  filed. A finding the operator closed as not planned, accepted or refuted silences every
  subject its title covers. After a failed reconcile the updater's hold stops every
  package install but one try at each newer host package.
- **Required evidence, every run:** one count line per signal in the journal under
  `backprop`, such as `alerts: <n> alert(s) over their weekly episode budget, last 7d; ...`,
  one row per gap with its action, and one line per write naming the issue it created,
  touched or commented on. The count line ends `<n> past the write limit` when `--limit` left
  decided writes out. A register write that fails prints a `failed:` line and the run exits 1.
  A write the register refuses because the operator closed or ruled on the finding prints a
  `refused:` line and is no failure. A signal whose source cannot be read prints `<signal>:
  unreadable: <reason>`, the others still run, and the run exits 75, unless a write also
  failed. Any non-zero exit makes OnFailure= page Discord through homelab-alert.
- **Next-run review:** a page names homelab-backprop.service. Read `journalctl -t backprop`.
  A `failed:` line means that write may be missing from the register, and the text after it is
  what `findings.py` printed. A failed `open` may still have created its issue, so run
  `findings.py history <name>` before filing it by hand. The next weekly run decides the gap
  again if it still recurs.
  An `alerts: unreadable` line means the Prometheus route did not answer, which `probe.py
  targets` and `probe.py alerts` confirm. A `landings: unreadable` line names the host whose
  verdict log it could not read, which `probe.py landing-verdicts` confirms. A `sweep:
  unreadable` line means `gh api` failed or no sweep ran in a week; a `hooks:` or `autofix:`
  one means that Loki did not answer or held no line in the window. A `triage: unreadable`
  line means the Prometheus route did not answer. A `findings.py
  history` line means gh or GitHub failed. To review what the loop filed, run `findings.py
  history backprop`, and close a wrong finding as refuted so the next run skips it.

ENFORCED: hosts/lib/tests/components/test_backprop_component.py, which renders the package and
holds the unit, the timer's enable link and the page a failed run sends.
