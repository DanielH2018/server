# Production backprop

`scripts/dev/backprop.py` compares production signal with a stated target, attributes each
gap to the file that owns it, and files the gap into the findings register. Fan-out then
claims, fixes, reviews and lands it like any other finding. The next run measures the signal
again, so a fix that did not hold comes back as a regression.

## Why it exists

Almost every signal the homelab produces ends at a page, a gauge or a person. Alerts,
monitor-bridge checks, autofix-bridge actions, landing verdicts, `DEPLOY_HOLD`, flaky CI
reruns and Claude telemetry all measure a gap. None of them files it. The one automatic
issue filer, `scripts/dev/scheduled_report.py`, opens a bot-authored issue that the
register does not read. Prometheus held 609 alert episodes across 193 alerts in the 14 days
to 2026-12-02, and nothing counted how often an alert fired and cleared.

## Alert recurrence

`backprop.py alerts` reads 7 days of `ALERTS` through
`scripts/diagnostics/probe_lib/alerts.py:alert_episodes`, the code behind
`probe.py alerts`. An alert is a gap when its cleared episodes reach its budget:

- A warning that cleared 5 or more times, or a critical that cleared 2 or more times
  (`EPISODE_BUDGET`).
- A one-step episode does not count.
- A shadow alert is left out, because it pages nobody.
- An alert firing now is left out whole. A live incident belongs to the pager and the
  triage poller.

Each gap is attributed to the rule file that declares `alert: <Name>`. A file whose first
line starts `# GENERATED` is cited only when no hand-written file declares the alert, so a
host rule cites its table under `rule-tables/`.

## The decision table

The finding's title names the alert and its service and carries no count.
`findings.py open` fingerprints the title and the cited file, so a count in the title would
file a new issue on every run. A finding a person wrote earlier never matches that
fingerprint, so the tool also reads `findings.py history <AlertName> --json`. It keeps the
findings whose title names the alert and not the same alert on another service.

| What the register holds | Action |
|---|---|
| An open finding | `touch`. The third sighting escalates it. |
| A finding closed as not planned, accepted or refuted | `skip`. The operator ruled on it. |
| A finding closed as fixed, with episodes at or over budget from the day after its close | `regression`: a new finding that names the closed one. |
| A finding closed as fixed, with episodes under budget from the day after its close | `held`. Nothing is filed. |
| No finding | `open`, with `--file` set to the rule and `--source backprop`. |

The count starts the day after the close because `closed` is a date with no time, and the
fix deploys after the issue closes.

## What is automatic and what the operator approves

- **Automatic:** reading, comparing, attributing, and filing or touching a finding. A run
  makes at most `--limit` writes (3 by default) and at most 10 history lookups, because
  each lookup is a GitHub search.
- **Operator-approved:** each budget and each new signal, as a reviewed PR; arming a timer;
  the identity that files; and every finding about `authelia` or `crowdsec`, which is filed
  to the security domain with `--manual`.

The tool writes findings, never code. Fan-out's review phase and `land.sh` stay between a
finding and production.

## Running it

A dry run prints one count line and one row per gap with its decided action:

```bash
uv run python scripts/dev/backprop.py alerts
```

To carry the decisions out, run it as the operator's GitHub identity:

```bash
uv run python scripts/dev/backprop.py alerts --file-findings
```

`findings.py` reads only issues opened by `REGISTER_AUTHOR`
(`scripts/dev/findings_lib/issue_model.py:74`). A run under the agent's
`claudemachineacct1` token files findings that `next` never lists.

## Planned slices

Each slice reads one more signal into the same decision table.

1. A daily daniel-box timer runs `alerts --file-findings`, with an Autonomous-role contract.
   It waits on the identity decision above.
1. Closed `backprop` findings are measured again after their closing PR, and a fix that held
   gets a comment.
1. A rule may carry its own episode budget as an annotation.
1. Landing verdicts from both hosts' `landing-verdicts.jsonl`, attributed to the `land_lib`
   module behind each verdict.
1. Flaky tests from `ci_rerun_jobs` and the nightly sweep. This retires
   `scheduled_report.py`'s separate issue for the sweep.
1. Claude setup friction from OTEL permission prompts, hook errors and spend, with every
   finding operator-gated.
1. autofix-bridge actions, and the unrouted episodes the triage poller records.
