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

An alert that is meant to fire and clear often on one service gets its own budget in
`scripts/dev/backprop_lib/alert_signal.py:BUDGET_OVERRIDES`, keyed by alert and service, with
the reason beside it. The same alert on another service keeps its severity's budget. Each key
must name an alert a tracked rule file declares, and
`scripts/dev/tests/repo_tools/test_backprop_alert_signal.py::test_every_real_override_names_a_declared_alert_and_gives_a_reason`
fails one that does not. Closing an alert's finding as accepted silences the alert; an
override only raises its threshold.

**HISTORY —** the design approved on 2026-12-02 put the budget on the rule as an annotation.
That would rewrite the Prometheus rules ConfigMap, and restart Prometheus through a k8s
deploy, on every budget change, and 28 rule test files compare annotation sets whole. The
table keeps the budget beside the code that reads it.

## Landing verdicts

`backprop.py landings` reads each PR's newest landing record on both landing hosts through
`scripts/diagnostics/probe_lib/landing_verdicts.py:gather`. It counts the distinct PRs whose
final verdict in the 7-day window was each failing verdict, and a verdict that ends 3 or more
PRs (`PR_BUDGET`) is a gap. It cites the verdict's member of
`scripts/deploy_tools/land_lib/outcome.py:Verdict`, because a verdict that several PRs end on
points at the pipeline, not at one PR. Some rows do not count:

- `settled`, `intended-outage`, `nothing-to-deploy` and `deferred`, which are not failures.
- `merge-conflict` and `pr-ci-red`, which describe the PR itself.
- A `refused` landing with exit 75, which merged nothing and only asks for a re-run. Every
  other failing verdict with exit 75, such as `ci-timeout` or `merge-timeout`, is a wait that
  ran out, and it counts.
- A landing whose recorded cause is in `NOT_FAILURE_CAUSES`
  (`scripts/dev/backprop_lib/landing_signal.py`): `promote-held` and `promote-timeout`, which
  a later promotion finishes, and `needs-approval` and `pr-closed`, which describe the PR.
  One `DEPLOY_HOLD` ends every PR merged while it stands, so counting `promote-held` read one
  hold as several failures. The failure that set the hold, such as `soak-failed`, still counts.

A host whose log cannot be read makes the signal unreadable rather than counting half the
landings. The verdict log records each landing's `VERDICT:` line and its cause, and the
finding names the cause beside each PR. A record written before the cause was recorded names
none and still counts; its landing log has the cause.

One verdict is one gap, so the finding's title and budget stay the verdict's. Its detail
counts the verdict's PRs by cause and cites each cause's member of
`scripts/deploy_tools/land_lib/outcome.py:Cause`, because two causes of one verdict, such as
`promote-held` and `soak-failed` beside `deploy-failed`, have different owners and remedies.
A record with no cause is counted as `unrecorded`.

## Nightly sweep failures

`backprop.py sweep` reads the last week of `.github/workflows/pytest-sweep.yml` runs on
master. The sweep runs pytest with `--github-report`, so each failing test is a check-run
annotation whose title is its node id and whose path and line are where its assertion raised.
The signal reads those annotations through the GitHub API, with no log text. Failures group by
the file their assertion raised in, so tests that all fail in one shared helper are one gap,
cited at the helper. A file that failures raised in on 2 or more nights (`NIGHT_BUDGET`) is a
gap. A failed run whose annotations name no test counts against the workflow file, so a sweep
that breaks before pytest runs is not read as clean.

## Hook errors

`backprop.py hooks` counts Claude Code's `hook_execution_complete` events per `hook_name` in
the telemetry Loki through `otelq`, as LogQL metric queries, so no line limit cuts them short.
A matcher whose runs reported a non-blocking error 5 or more times (`ERROR_BUDGET`) is a gap. A
blocking result is a deny doing its job and does not count. `hook_name` is the event and
matcher, such as `PreToolUse:Bash`, not the script. The hooks live in the dotfiles repo, so
the finding goes to that register with `--reserve`. A week with no hook run at all is
unreadable, never clean.

## autofix-bridge actions

`backprop.py autofix` counts autofix-bridge's `Blocklisted + re-searched` lines per app and
reason in the homelab Loki with a LogQL metric query. The reason's text after its first colon
names one release, and its digits name one episode, so both are removed before counting. A
reason that drove 10 or more actions (`ACTION_BUDGET`) is a gap.

The finding cites the actuator that wrote the reason
(`scripts/dev/backprop_lib/autofix_signal.py:source`). A Sonarr or Radarr line cites
`item_reason` in `k8s/roles/autofix-bridge/files/autofix.py`. A Lidarr line in the
dead-torrent shape cites `DeadRecord.reason` in `lidarr_stalls.py`, and any other Lidarr line
cites `plan` in `lidarr_imports.py`. Each action is the bridge working as designed, so the
finding says where that actuator's fix usually lies. For a dead torrent, that is the Lidarr
re-grab loop the operator ruled to wait out, or indexers that offer torrents with no seeders.

## Unrouted triage falls

`backprop.py triage` reads `homelab_triage_unrouted_falls_total` over 7 days from Prometheus
as a range query, per `alertname` and `service`. The triage poller on daniel-box counts a fall
there when `poll_routes` has no key for the alert, in every poll mode, and node_exporter
publishes the file through `publish-textfile`. A fall routed to `none`, or held back because
its service is on the restart allowlist, is a decision and is not counted. An alert with 3
or more counted falls (`scripts/dev/backprop_lib/triage_signal.py:FALL_BUDGET`) is a gap,
cited at `poll_routes` in `hosts/components/claude-code/templates/claude-triage-pins.j2`.
`scripts/dev/backprop_lib/triage_signal.py:fall_times` stamps each fall at the step its
counter rose in, so a route fixed mid-window is judged only on the falls after the fix. The
first sample of a series in the window is its baseline, so the first fall of a new alert
goes uncounted. The signal never reads `shadow.jsonl`, which the poller stops
writing once it is armed.

## The decision table

The finding's title names the alert and its service and carries no count.
`findings.py open` fingerprints the title and the cited file, so a count in the title would
file a new issue on every run. A finding a person wrote earlier never matches that
fingerprint, so the tool also reads `findings.py history <AlertName> --json`. That search
matches an issue's body as well as its title, so each row below says how much of the hit's
title must be about the alert.

| What the register holds | Action |
|---|---|
| An open finding whose title names the alert | `touch`. The third sighting escalates it. |
| A finding closed as not planned, accepted or refuted, whose title names the alert or its service | `skip`. The operator ruled on it. |
| A finding closed as fixed, whose title opens with the alert, with episodes at or over budget from the day after its close | `regression`: a new finding that names the closed one. |
| The same, with episodes under budget from the day after its close | `held`. Nothing is filed. |
| None of these | `open`, with `--file` set to the rule and `--source backprop`. |

A title that names the alert with a service in parentheses, as the tool's own titles do,
matches only that service. A fixed finding that mentions the alert in passing, such as
#8252 ("wg-easy's ExtraProbeFailed flaps with PiLoadHigh"), is no evidence about the alert,
because it fixed something else. A ruling counts when its title names the service, because
the operator often rules on a host's state rather than on one alert: #8234 ("daniel-pi runs
saturated") names `PiLoadHigh` only in its body, and it silences both `PiLoadHigh` and
`SystemdUnitsFailed` on `daniel-pi`. This errs toward silence. To bring an alert back, reopen
or retitle the ruling.

The count starts the day after the close because `closed` is a date with no time, and the
fix deploys after the issue closes.

### A search that was cut off

One search returns at most 100 hits (`scripts/dev/backprop_lib/register.py:SEARCH_LIMIT`). A
full page may have cut off the ruling that silences the gap, so the tool turns an `open` or a
`regression` into a `skip` whose reason says the search was cut off. A `touch` still stands,
because the open finding it needs is on the page. When the search for the tool's own findings
is full, the `alerts` signal prints a note instead, because a fix that held may be missing.

### The write order

A signal decides every gap before it writes anything, so a failed lookup leaves nothing half
written and a rerun repeats nothing. It then spends its `--limit` writes in this order
(`scripts/dev/backprop_lib/register.py:carry_out`):

1. Each `open` and `regression`, worst gap first.
1. Each comment confirming that a fix held.
1. Each `touch`, worst gap first.

A touch only counts one more sighting, so in a busy week an open finding gets fewer of them.
The signal's count line says how many decided writes the limit left out. A failed write counts
against the limit, because a failed `open` may already have created its issue.

## Confirming that a fix held

A finding this tool filed, once closed as fixed, is measured again
(`scripts/dev/backprop_lib/alert_signal.py:fixes_to_confirm`). The run reads the tool's own findings with
`findings.py history backprop` and judges each one only after a whole 7-day window has passed
since the day after it closed. Every episode in the window then postdates the fix, so a quiet
first day cannot pass for a fix. When the alert is not firing and cleared fewer times than its
budget, the run posts one comment that opens with `HELD_MARKER`. Before it posts, it reads the
finding's comments with `findings.py show --json` and skips a finding that already carries
one. The comment counts against `--limit`.

A fix that did not hold needs no step of its own. The alert comes back as a gap, and
`findings.py open` with the same title and rule file matches the closed finding's
fingerprint and reopens it as a regression.

## What is automatic and what the operator approves

- **Automatic:** reading, comparing, attributing, filing or touching a finding, and
  commenting that a fix held. A run makes at most `--limit` writes (3 by default) and at
  most 24 register reads, 10 of them for one signal's gaps, because each lookup is a GitHub
  search.
- **Operator-approved:** each budget and each new signal, as a reviewed PR; arming a timer;
  the identity that files; and every finding about `authelia` or `crowdsec`, which is filed
  to the security domain with `--reserve`.

`hosts/components/backprop/` runs `all --file-findings` every Monday at 23:53 UTC on
daniel-box, as the checkout owner with that user's own gh login. Its `CLAUDE.md` holds the
Autonomous-role contract. The run is weekly because each signal reads a 7-day window: a daily
run would count each occurrence seven times and re-observe each open finding every day.

**HISTORY —** on 2026-12-02 the operator chose to file with their own token rather than make
the register accept the agent's `claudemachineacct1` account as a second author.

The tool writes findings, never code. Fan-out's review phase and `land.sh` stay between a
finding and production.

## Running it

A dry run prints one count line per signal and one row per gap with its decided action. Name
one signal, or `all`:

```bash
uv run python scripts/dev/backprop.py all
```

To carry the decisions out, run it as the operator's GitHub identity:

```bash
uv run python scripts/dev/backprop.py all --file-findings
```

`findings.py` reads only issues opened by `REGISTER_AUTHOR`
(`scripts/dev/findings_lib/issue_model.py:Issue.admitted`), plus the scheduled workflows'
reports. A run under the agent's
`claudemachineacct1` token files findings that `next` never lists.

## What it does not read

- **Permission prompts.** An OTEL `tool_decision` cannot tell a person's answer from a
  settings rule or claude-guard's headless refusal in an SDK-hosted session, and a read is cut
  off at its `--limit`. A weekly prompt count would measure a proxy, so the hooks signal reads
  hook errors instead.
- **`ci_rerun_jobs`.** Fan-out has recorded one rerun ever, and its outcome was never set. The
  sweep signal reads the nightly sweep's failures instead.
- **`shadow.jsonl`, the episode log the triage poller writes.** Its owner, `claude-triage-ctl`, is the only reader,
  and widening that access is a change to the triage component, not to this tool.

`scripts/dev/scheduled_report.py` stays. It reports each red sweep on the day it happens,
while the sweep signal reports a failure that keeps coming back, so neither replaces the
other. This tool retires no code.
