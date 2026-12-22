# Claude tooling in this repo — reference

The long form of `CLAUDE.md` → *Claude Tooling in This Repo*. That section keeps one directive
per tool, the part that has to be in context whether or not anyone opens this page. Everything
here is detail you read when you are working on one of these tools, or when one of them has
just surprised you. A hook that denies prints its reason.

## `scripts/diagnostics/probe.py`

Read-only homelab diagnostics, allow-listed (no prompt). It resolves a k3s workload's current
Service ClusterIP through `kubectl`, and a Pi container's address through `docker inspect`. Prefer
it over curling a hand-copied IP, which goes stale when a pod or container is recreated.

To see every subcommand with a one-line description, run
`uv run python scripts/diagnostics/probe.py --list`. The list comes from the `REGISTRY` in
`scripts/diagnostics/probe_lib/subcommands.py`, built on the shared `scripts/lib/cli_registry.py`
(the same named-entry shape monitor-bridge's check registry uses, in that role's
`files/registry.py`).

Each subcommand declares itself once, as a `scripts/diagnostics/probe_lib/cli_parser.py:Subcommand`
in the `probe_lib` module that backs it. The declaration holds the name, the `--list` summary,
the argparse help, a function that adds the arguments, the `run` callable, and the exit clause
of a verdict subcommand. `scripts/diagnostics/probe_lib/subcommands.py:SUBCOMMANDS` lists the
declarations in the order `--help` prints them, and
`scripts/diagnostics/probe_lib/subcommands.py:build_parser` adds each entry's parser to
`cli_parser.py`'s top-level parser. To add a subcommand, declare it in its module and add it to
that list. A census row, `probe-cli-parser-names-no-subcommand`, fails when `cli_parser.py`
builds a subcommand's parser itself.

The registry also drives dispatch: `main()` calls an entry's callable directly. Four
subcommands with a callable (`health`, `targets`, `metric`, `loki-query`) answer from it only
for some flags, so `main()` routes them by hand
(`scripts/diagnostics/probe.py:ROUTED_IN_MAIN`). A subcommand with no callable streams through
`plan()` in `scripts/diagnostics/probe_lib/curl_pipeline.py`, which also declares the three
subcommands that only stream.

### Exit codes and the verdict line

Every verdict subcommand exits by one contract, `CONTRACTS["scripts/diagnostics/probe.py"]` in
`scripts/lib/exit_codes.py`. Exit 0 and 1 are what the probe observed. Exit 75 means the probe
could not read its source, such as a failed curl, an ssh that never reached daniel-pi, or a
Prometheus query that returned no series. On 75 the failed read is on stderr, and the right
response is to retry rather than to investigate the thing probed (#4444). Each verdict
subcommand's `--help` states what 0 and 1 mean for it.

A verdict subcommand's last stdout line is `PROBE-VERDICT: <ok|fail|unreadable> (<detail>)`,
or `skip` when `health` exits 3 because the tag names nothing it can check.
`main()` prints it from the exit code through `lib.exit_messages.verdict_line`, so every subcommand
shares one vocabulary (#4454). `--json` and `--dry-run` print no verdict line, because a trailing
line would break a JSON document or a command list. The prefix is not bare `VERDICT:`, because a
landing's log carries `probe.py health` output and is grepped for `^VERDICT:`.
A subcommand whose declaration carries an exit clause is a verdict subcommand. `ha` judges
only the nested subcommands `scripts/diagnostics/probe_lib/ha.py:VERDICT_HA_SUBCOMMANDS` names.
`scripts/diagnostics/tests/probe_landing/test_probe_registry.py` checks that the subcommands the
parser accepts equal the registry's names, and that every `probe_lib` module with a
`run_*`/`main` entry point is registered.

### Measurements and invariant checks: `b2-spend`, `usage`, `vip-placement`, `readonly-rbac`, `shed-set`, `stray-claims`, `takeover`, `uptime-robot`

Eight subcommands turn a fact an operator once had to remember into one they can re-derive. Each
has its own test under `scripts/diagnostics/tests/`.

- **`b2-spend [--since 24h]`** sums the Class B spend per volume out of Longhorn's own "changed
  blocks" log lines, because B2 has no usage API (`probe_lib/b2_ledger.py`). It reads Loki
  only and spends nothing on B2. The model covers backups only, so it is a lower bound on the
  console's figure. It joins each volume to its `spec.backupTargetName` and charges only the
  B2-target volumes to the "Class B measured" figure; the R2-target ones print as their own
  excluded subtotal, because R2's caps are monthly and vast. A volume whose target does not
  resolve counts against B2 — a failed join must not read as a quiet day during a cap incident.
- **`usage [--all]`** prints four tables from Prometheus and the live IngressRoutes
  (`probe_lib/usage.py`). The first counts each service's requests over the whole retention
  window, which it measures and prints, about 22 days. It sums the service's LAN, public and API IngressRoutes, and shows
  the `-monitoring` routes in their own column, outside the total. A service whose total is
  0 can still have a busy monitoring route, so read both columns before calling it unused.
  Traefik creates a route's series only on its first request, so the verb lists the live
  IngressRoutes through `kubectl` and prints a service no client has requested as a 0 row.
  The second compares each Running container's memory request and limit with its 7-day p95
  working set, and flags a p95 above 80% of the limit or more than 25% from the request.
  The third compares each container's CPU request and limit with its 7-day p95 rate, beside
  its worst 15-minute window of CFS throttling and of CPU and memory PSI `some`. It flags a
  p95 above 80% of the limit and PSI over 10%. It also flags a throttled container whose pod
  met `ContainerCPUThrottled`'s condition: over 25% of periods throttled and over 0.05 cores
  lost, summed over the pod's containers in one window. The table therefore answers that
  alert after the fact. The fourth lists each PVC's fill and its days to full at the
  7-day growth rate. Without `--all`, the last three list only the flagged rows. It is a report, not a verdict: exit 0,
  or 75 when a query or the IngressRoute read fails.
- **`vip-placement`** reads the Services, EndpointSlices, L2Advertisements and Nodes, and exits
  1 naming any `externalTrafficPolicy: Local` MetalLB VIP with no Ready endpoint on the node
  that announces it (`probe_lib/vip_placement.py`). Host probes stay green through that
  blackout, which is why it exists. A read that came back empty exits 75.
- **`readonly-rbac`** asks live RBAC whether the SA plain `kubectl` runs as still refuses
  `get`/`list` on Secrets and `create`/`delete` on pods, and exits 1 naming any verb it gained
  (`probe_lib/readonly_rbac.py`). A refused control verb exits 75, because then the denials
  prove nothing.
- **`uptime-robot`** lists the account's Uptime Robot monitors through the API, and exits 1
  naming any id `docs/monitoring/alerting/uptime-robot-monitors.md` documents that no longer exists or is paused
  (`probe_lib/uptime_robot.py`). Its key is the SOPS key `uptimerobot_api_key`, which the
  operator holds, so an agent session gets exit 75.
- **`shed-set`** prints the Deployments and StatefulSets to scale to zero when one node is
  lost, so the tiered services fit on the survivor (`probe_lib/shed_set.py`). The set is every
  k8s entry with no `tier:`, derived by `shed_entries` in `template_filters/service_tier.py`, and
  each role is rendered to name its scalable workloads. It reads the inventory only.
- **`stray-claims`** exits 1 naming each live PersistentVolumeClaim that no role renders,
  such as a claim a retired role left Bound (`probe_lib/stray_claims.py`). It renders every
  k8s tag and lists the claims with one `kubectl get pvc`. A claim a role creates at run
  time, such as the restore drill's `restore-drill-<pvc>`, takes a `RUNTIME_CLAIM_PREFIXES`
  entry with its reason. A failed or empty read exits 75.
- **`takeover <tag>`** lists the field paths Flux's first apply of a tag strips: a field a
  manager `kustomize-controller` cleans owns, such as `kubectl-rollout`'s `restartedAt`, that no
  other manager owns and the render omits (`probe_lib/takeover.py`). It renders the tag and
  reads each live object with `--show-managed-fields`, and prints paths only. The objects it
compares are the files each rendered `kustomization.yaml` lists under `resources:`, so a role's
vendored `files/upstream/` objects are compared and its `patches/` are not (#5721). A tag with no
  rendered object live exits 75. `docs/deploy/flux-deploy-plane.md` (*What a takeover strips*) has the
  rules and the operator's `flux diff kustomization` command.

### `flux [tag...]`

`flux` prints each Flux Kustomization in `flux-system` with its Ready status and reason, the
commit `lastAppliedOriginRevision` names, the commit its OCIRepository serves, and whether it is
suspended (`probe_lib/flux.py`). It makes one kubectl read. A tag adds its `-deferred`,
`-snapshot`, `-prepull`, `-precheck` and `-verify` Kustomizations and the shared `soak`, and no
tag lists every Kustomization. It exits 1 when a printed row is not Ready for another reason, is suspended or is
Ready at a commit other than its source's, and when a named tag has no Kustomization. A row
that Flux is still reconciling, or that waits on a dependency (reason `Progressing`,
`ProgressingWithRetry` or `DependencyNotReady`), prints under `PENDING` and does not fail the
probe. A `DependencyNotReady` row whose dependency failed is the exception: it fails the probe,
and `cc-wait flux` reads it as failed. A failed read exits 75.

To wait for Flux to apply a commit, run `cc-wait flux <name> [--revision SHA]`. It exits 0 when
the Kustomization is Ready at that commit, 1 when it failed there and 3 when it is suspended.
Without `--revision` it waits for the commit the source serves. `scripts/diagnostics/flux_wait.py`
is the source, and its docstring lists which readings keep the wait open.

### `alerts [--days N --check X]`

Reads firing-alert history from Prometheus' `ALERTS` over `--days`, one row per firing
episode. One `query_range` returns a sample for every step an alert fired. A series' samples
within two steps of each other are one episode, and `--gap-min` pins that gap by hand. The step
is 60 seconds and widens past about a week to stay under Prometheus' per-series point cap.
Prometheus' size cap holds less than its configured 30 days, so a window past what it holds
returns nothing older, and the command warns on stderr with the oldest sample's age.

**Every episode row carries both ends, in UTC**, so a row compares directly against
`journalctl --utc` output. Shadow alerts are listed and marked `shadow`, because Alertmanager
routes them to its `blackhole` receiver and they page nobody. Watchdog fires always and is left out.

**The `loki-homelab` ruler's alerts have no history here.** The ruler sends them to Alertmanager
directly, so they never reach `ALERTS`, and Alertmanager keeps none. `monitors` shows the ones
firing now; for an older episode, query the rule's LogQL with `probe.py loki-query`. A read that
fails exits 75 rather than printing an all-clear.

### `arr <app> <api-path>` redacts the credentials it reads

`notification`, `downloadclient`, `indexer` and `importlist` return objects whose
`fields[].value` hold a live credential — the Discord webhook URL, the qbittorrent password,
an indexer API key. The subcommand is read-only against the app, which says nothing about the transcript: an
`arr sonarr notification` call put the `arr_discord_webhook_url` value into an agent transcript,
and the webhook had to be rotated (#1388, #1389).

`redact_arr_payload` in `probe_lib/arr.py` masks those values with `<redacted>` before
anything is printed, on the `--json` path as well as the pretty-printed one. **Two signals
decide, because neither is enough alone.** The *arr API labels a field's `privacy` as `apiKey`,
`password` or `userName`, but it labels the Discord `webHookUrl` as `normal` — so a name-based
list backs the label up, and a field is redacted as soon as it is *named* like a credential.

Pass `--show-secrets` for the rare case where the value itself is what you need; it prints the
raw response, and what it prints lands in the transcript.

### `monitors` answers "what is down"

`monitors` reads three sources, in order:

1. `ALERTS{alertstate="firing"}`, grouped by severity and `service`. A non-shadow `critical`
   or `warning` alert exits 1. `info` alerts print as notes, and shadow alerts print under their
   own heading, and neither changes the exit code.
2. The active alerts Alertmanager holds that `ALERTS` lacks, marked `(Alertmanager only)` and
   counted the same way. The `loki-homelab` ruler sends its alerts, such as
   `HostOutOfMemoryKill`, to Alertmanager directly, so `ALERTS` never carries them.
3. Alertmanager's active silences.

**A result without the Watchdog alert exits 75.** Rule evaluation always fires the Watchdog, so
an empty `ALERTS` without it is a dead evaluator, not a healthy estate.

### The Pi's own first-command triage

daniel-pi runs no kubelet, so `targets`, `alerts` and `health --docker` each need a
`--pi`-shaped answer of their own rather than the cluster's — this is the Docker-plane
equivalent of the cluster checks above, backed by `probe_lib/pi_plane.py`.

- **`targets --pi`** — Prometheus scrape-target health, scoped to daniel-pi. The declared job
  set (`node-pi`, `dockerd-pi`, `containerd-pi`) is parsed from `k8s_pi_client_ip` static targets in
  `k8s/roles/observability/templates/config/prometheus.yml.j2` rather than hand-listed, so a renamed or added job needs no change here.
  A declared job absent from the live set is reported MISSING and fails the gate — dividing the
  Pi's own live set by itself would repeat `monitors`' N/N-up mistake.
- **`alerts --pi`** — scopes the firing-alert history to daniel-pi. An alert is the Pi's when
  its `job` is one of the Pi's scrape jobs in `prometheus.yml.j2`, or its `service` is
  `daniel-pi`. The jobs are the `k8s_pi_client_ip` targets above plus `blackbox-pi-ports`,
  whose targets are the Pi's published container ports (`PiPortDead`).
- **`pi containers`** — one ssh call to daniel-pi (`docker ps -aq` piped into `docker inspect`
  in the same remote shell, so this is a single ssh invocation regardless of container count)
  rendering name/image/status/health/networks for every container on the host. Flags a running
  container with an empty `Networks` map — the reboot-detach failure recorded in
  `containers-lose-network-across-pi-reboot.md` (`Up (healthy)` with no network at all) — and an
  unhealthy healthcheck. A merely stopped container (this host runs the short-lived
  `docker-proxy-lifecycle` sub-proxy) is not flagged; gating on any non-running container would
  read red on a normal day. `PI_CONTAINERS_TIMEOUT` in `pi_plane.py` sits at 45s, above the
  3.65s–19.3s measured on the live Pi (almost all ssh/exec overhead on a Zero 2 W), rather than
  at `core.py`'s 10s HTTP default.

### `health <svc>`

A k8s post-deploy gate. Its argument is a deploy TAG, not a workload name. It gates the
PRODUCTION cluster unless you say otherwise: pass `--cluster prod|stage`, and
`scripts/lib/kubectl.py` refuses when the local kubectl serves a different cluster (#1663).

It exits 0 only when the Deployment **or DaemonSet** is fully rolled out
(observed generation caught up, every replica updated + ready + available) **and** no container
restarted in the last 180s. An unreadable restart time counts as recent, so it fails closed.
When a container has no exit record, the gate reads its running start time, because the last
restart cannot be later than that.

Both halves matter — readiness flips a Deployment to Available before a bad liveness probe starts
killing it, so a rollout check alone reports green on a crashlooping pod.

After a passing rollout verdict, the gate reads the alert plane (M6 B-1,
`scripts/diagnostics/probe_lib/health_alerts.py`). The selector is C7's *Health gate* in
`docs/archive/contracts.md`, which D5's soak shares. A firing alert labelled
`service="<tag>"` fails the gate when it is `critical` or carries `verify="true"`, is not a
shadow rule or the Watchdog, and became active after the tag's reference time. That time is
when the tag's Kustomization first reported its current revision. Each ingress probe of the tag must then
report a `probe_success` of 1 sampled after the rollout. The gate waits up to 90s for that
sample and re-reads a failing verdict once after 60s. A tag whose entry renders no ingress
route skips the probe half. A routed tag with no series at all fails when Prometheus has
loaded its `blackbox-ingress` target, because that probe stopped reporting. It passes with a note when
the target is not loaded yet: the route was added since `observability` last deployed. A
Prometheus read that fails exits 75, never a pass. The Pi's
`--docker` path does not read the alert plane.

For the `coredns` and `longhorn` tags, a passing rollout verdict also runs a plumbing check
before the alert plane (`scripts/diagnostics/probe_lib/health_plumbing.py`). The `coredns`
check fails on an empty `NodeHosts` key in ConfigMap `kube-system/coredns`. It also fails when
`kubernetes.default.svc.cluster.local` or `pi.hole` does not resolve through the `kube-dns`
Service. A `Corefile` edit rolls no pod, so the check first waits until 120s after the last
write of the `Corefile` key, the time kubelet's sync and the `reload` plugin take to apply it.
The dig runs from this host, so the check exits 75 on a host that is not a node of
the cluster kubectl serves. The `longhorn` check fails when the live `longhorn` StorageClass's
parameters differ from the class in ConfigMap `longhorn-system/longhorn-storageclass`. The fix
for that is an **operator-only** delete of the class, which longhorn-manager recreates. Each
check runs only once its tag resolves to a k8s role.

The gate reads the role's workloads from the role's files in the checkout it runs from. It
exits 75 rather than judge from an old definition: when `origin/master` holds the role and this
checkout does not, and when `origin/master` changed the role after this checkout's HEAD
(`scripts/diagnostics/probe_lib/health_checkout.py`, #5909 and #5912). It also exits 75 when `origin/master` changed the tag's `owner` in host_vars since this checkout, because `owner` picks the gate path. The read uses the local
`origin/master` ref, so it is as fresh as the last fetch. To gate a merged change, run the probe
from a checkout at or after the merge commit.

`--docker` inspects the Pi's container over ssh instead.

A role with no Deployment/DaemonSet/StatefulSet but a CronJob (configarr and pi-peer-backup) is gated the same way on its most recent Job instead
(`scripts/diagnostics/probe_lib/health_cronjob.py`'s `format_cronjob_health`): the Job must have
succeeded, be newer than the deploy that just ran, and carry no restarted container.
`homelab-readonly`, the identity `probe.py` runs as, cannot
create a Job (the `view` ClusterRole it is bound to refuses it), so this only ever reads a Job that already exists, never triggers one.
It reads the Jobs the CronJob owns and the gate Job Flux runs in `<tag>-verify`, which names no
owner.

"The deploy" is the revision Flux applies. Its gate Job is the one whose pod template's
`homelab/role-digest8` equals the first eight characters of Kustomization `<tag>`'s
`homelab/content-digest`. With no such gate Job the check fails, and otherwise it judges the
newest Job, which is that gate or a later firing. When no Job has landed since that revision, the
check falls back to the CronJob's own daily/weekly schedule: the
previous run must have succeeded and not be more than twice its interval old. Any other
schedule shape fails closed rather than guess an interval. A role with neither a workload nor a CronJob (media-volume, netpol-baseline) still
reports "declares no rollout-checkable workload" and exits 3 (`PROBE-VERDICT: skip`), which
the deploy notifier skips.

### `landing [--json]`

`landing` answers CLAUDE.md's *When to wait* list from a running session. It prints three
things: what would stop a landing now, the `land.sh` runs in flight, and the
worktrees with the issues each has claimed. While something blocks, the text view lists the
worktrees holding a claim and counts the rest; otherwise it prints only the count. Exit 1 means something blocks. `--json` prints one
document with every worktree, for `jq` or an agent to read.

A blocker is one of two states: a `DEPLOY_HOLD` that reads anything but `none`, or a red
master CI run. The command computes that list itself, so every surface that shows it agrees.
Each fact comes from a reader that already exists:

- The serial landing comes from `land_lib.serial_lock.serial_landing`. It answers from
  `/proc/locks` on daniel-box and through one ssh call on daniel-server. A live serial landing
  is no blocker, because `land.sh` waits in line behind it. The text view names the PR that
  holds the serial lock, and the run of that PR is marked `(serial)` in the list of runs in
  flight. `docs/deploy/landing/landing.md` says when the line names no PR.
- `DEPLOY_HOLD` comes from one `gh variable get`. The blocker line says the hold is set and
  leaves its value to the text view, because the value is free text.
- Master CI is the newest `ci.yml` run on master. A run in progress is pending, and a
  conclusion in `ci_verdict._CI_NO_VERDICT_CONCLUSIONS` is no verdict. Neither counts as red.
- deploy-ui's `/api/inflight` lists the runs in flight. A run's `VERDICT:` line is read with
  `land_lib.detach.verdict_in` where its log is readable on this host. Elsewhere it comes from
  deploy-ui's `/api/log`, which serves only the logs of runs deploy-ui started. So off
  daniel-box, a terminal run shows no verdict.
- A blocker line carries no age. The mod puts the blockers in the system prompt, and a line
  that changed each minute would rewrite the prompt on every turn.
- `findings.py claims --json` gives the claims. A claim joins a worktree from
  `git worktree list` on its branch, or on the issue numbers a fan-out batch worktree's
  name carries (`fanout-<n>-<n>`). A fan-out batch's issues are claimed under the
  orchestrator's branch, so the branch alone matches none of them. The pane lists a claim no
  worktree works with `findings.py`'s own reason.

A source that fails is named in `errors`, and its field stays `null`. One read takes about 3 s
on daniel-server: one `gh` call, two deploy-ui GETs and one `findings.py` run.

### `landing-verdicts [<pr>] [--json] [--limit N] [--all]`

`landing-verdicts` reads the newest `VERDICT:` line of each PR you landed on either k3s
host, with its time, land.sh's exit code and the host that recorded it (#6325). Given a PR,
it prints that PR's line alone and exits 1 when no host has one. Without a PR, the first line
counts the newest `--limit` PRs by host and by exit code, and the rows under it are the
landings that exited non-zero; `--all` lists every row. Read it instead of grepping a
background task's output file for `VERDICT`, which is a harness internal that disappears
with the session.

One call reads this host's file directly and the other host's through one
`host_reader.read_host`, which is one ssh call of about 0.3 s however many PRs it covers
([#9477](https://github.com/DanielH2018/server/issues/9477)). The alternative was for a
landing to write its record where both hosts read it. That puts an ssh write on every
landing's exit path and a second file each user must be able to write, and a record lost to
an unreachable host stays lost. A read that fails is repeated at no cost. A host that does not
answer adds a `note:` line naming it, and the rows that were read still print. A PR with no
row among the hosts that answered then exits 75, because an unread host is not an empty
record. The read of the other host is the file of the user ssh logs in as, at the default
path.

Every landing appends its line as it exits, plain, `--detach` or crashed, to
`$XDG_STATE_HOME/homelab/landing-verdicts.jsonl` (`~/.local/state/` by default;
`$LAND_VERDICT_LOG` overrides it). A handed-off landing is recorded by the user that handed
it off as well as by the lander unit. The file is per user and per host.
`land_lib/verdict_log.py` owns the format and the trim.

### `push-rules <branch> [--rev HEAD] [--remote origin]`

`push-rules` names the GitHub ruleset rule a push meets and why (#6327). GitHub prints `- Cannot
update this protected ref.` both when a ruleset refuses a push and when the pushing account
bypasses it, and names neither the ruleset nor the reason. The probe reads the rules matching
the branch from `rules/branches/<branch>`, then each ruleset's name, enforcement and
`current_user_can_bypass`. It evaluates each rule against the push from local git state: whether
the branch exists on the remote, whether the push is a fast-forward, and which new commits carry
no signature (`%G?` of `N`). It prints each rule that binds as `REFUSES` or `bypassed`. A signed
commit under `required_signatures` prints as a caveat instead: GitHub verifies the signature
against the pushing account's registered key, which the probe cannot read.

The bypass answer is for the `gh` login, which the probe prints beside the push remote's URL,
because `git push` may authenticate as another account. Exit 1 means at least one rule refuses
the push, and 75 means a read failed. A remote head this checkout never fetched is a failed read,
so fetch first.

The `auto-mode-bridge` hook points at this probe when a `git push` fails with `Repository rule
violations found`. On a push that printed `Bypassed rule violations`, it says the push landed.

### Host reads: `lander`, `builder`

These two read state that lives on one host, through `probe_lib/host_reader.py`. It runs one
stdlib reader there with `python3 -I -`: as a local process on that host, and otherwise as one
ssh call, so a probe never trips `ufw limit ssh`. Every read reports absent and unreadable
apart. A journal that `journalctl` hides from a user outside `adm` and `systemd-journal`
exits 75 rather than reading as a unit that never ran. `--dry-run` prints the command and the plan it
would send.

`lander [--pr N] [--since 6h]` reports the daniel-server batch lander on daniel-box
(`probe_lib/lander.py`). It prints the newest pass with its `eligible` or `ineligible` line
per PR, each landing the lander started with its exit code and `VERDICT:` line, and every
other PR a pass in the window named, with the newest line about it. The verdict is about the
lander, not the PRs. It exits 1 when the unit is not installed, when its newest run failed,
when no pass ran within two timer periods plus `TimeoutStartSec`, or when the newest pass
could not read daniel-server or GitHub. The landing logs sit under the operator's home. The
agent user cannot list them, so that section says unreadable and the verdict stands on the
journal alone.

`builder [-n 5] [--since 24h]` reports the host-package builder on daniel-box
(`probe_lib/builder.py`). It prints the reason and commit from `homelab_builder.prom`, the age
of the last fetch, every version `homelab_repo.prom` says the repository serves, the newest
builds, and the failures in the window. A failure is a builder line at priority err, or
systemd's one `Failed with result` line per failed run. It exits 1 when the reason is not `ok`
or `canary`, or when the last fetch is older than two timer periods plus `TimeoutStartSec`.

### `ha …`

Reads live Home Assistant state, authed with the SOPS `claude_ha_token`. `ha automation
<id-or-alias>` resolves the alias-slug≠id trap. See the home-assistant role's `CLAUDE.md`.

## `homelab-ui` MCP server

A headless Chromium Claude drives against the LAN routes, so it can *see* a service's UI
(navigate, click, type, accessibility snapshot, screenshot) rather than infer it from a status
code. This is the half `probe.py health` structurally cannot cover: readiness flips a Deployment
to Available while the UI behind it is broken. Registered user-scope, so it is per-operator config rather than a repo file, and
launched by `scripts/diagnostics/ui_mcp.sh`.

### The three things a browser needs here

The wrapper supplies all three.

- **DNS.** This host's resolver bypasses the LAN DNS, so `.local.<domain>` does not resolve to
  the cluster edge from a shell. The wrapper passes Chromium `--host-resolver-rules` pinned to
  the MetalLB ingress VIP — the browser equivalent of the `curl --resolve` pin
  `lib/observability.py`'s `k8s_endpoint` documents.
- **Auth.** Every `*.local.<domain>` route is Authelia `one_factor`, so the context loads a
  session cookie minted by `uv run python scripts/diagnostics/ui_login.py`. That login sets
  `keepMeLoggedIn`, which is load-bearing — the session config's `inactivity: '5m'` would
  otherwise expire the cookie between two idle minutes, where `remember_me: '1M'` applies only
  when the login asks for it.
- **Identity.** Every session signs in as the `claude-agent` Authelia account (no groups, no
  TOTP), never as the operator. `ui_login.py --check` refuses a state file that holds another
  account's session, so the wrapper mints a new one. The operator chose this on 2026-12-22.
- **Secrecy.** `domain` is SOPS-encrypted, so the config is generated into a 0600 file at launch
  instead of being written into `~/.claude.json`.

The agent user `claude` has no age key, so it takes the login from
`~/.config/homelab-ui/credentials.json`, which the host's package renders. `ui_login.py` reads
that file when it exists and SOPS otherwise. `docs/claude/sessions/claude-agent-user.md`,
*The homelab-ui login*, has the account's reach. The agent's own Node, `playwright-mcp`, Chromium and user-scope `homelab-ui`
registration come from `homelab-claude-agent-browser.service` in the `claude-code` host
component (`hosts/components/claude-code/`), behind `claude_code_agent_homelab_ui_enabled`. That registration passes `NODE_BIN`, because the
wrapper's default is a Node path in the operator's home.

`ui_mcp.sh` runs `playwright-mcp install-browser chromium` before it starts the server, for
either user. The install uses the playwright-mcp the wrapper is about to launch, so the
Chromium revision always matches it, and a playwright-mcp update needs no hand install. A launch
that finds the browser downloads nothing. The first launch after an update downloads about
150 MB inside Claude Code's MCP startup timeout; if the client gives up, the next launch
finishes the download. A failed install stops the launch.

`ui_login.py --verify <svc>` proves the cookie reaches the backend without involving the browser,
and it reads a portal 302 as a failure rather than as a reachable service.

### Recovering a stale browser session: `browser_close`, then navigate again

The MCP server reads the state file when it builds a browser context, not on each navigation.
So re-minting the session fixes the FILE and the browser keeps bouncing to the Authelia portal,
because its context still holds the cookie it was built with at launch. That symptom reads
exactly like a route that lost its session middleware.

`browser_close` is the reload. It disposes the context, and the next `browser_navigate` builds
a fresh one — which re-reads the state file from disk. Recovering from inside a Claude session
is three steps, and needs no session restart:

```bash
uv run python scripts/diagnostics/ui_login.py            # re-mint
uv run python scripts/diagnostics/ui_login.py --verify homepage   # the file is good
```

then `mcp__homelab-ui__browser_close` followed by any `mcp__homelab-ui__browser_navigate`.

The `-m ui` suite is unaffected either way — it launches its own server per run, so it reads the
state file as it stands.

`scripts/diagnostics/tests/ui_smoke/test_ui_state_reload.py` (marker `ui`) guards this procedure, so a
`@playwright/mcp` bump that changes what `browser_close` disposes fails a test. It launches its
own server against a private state file (`UI_MCP_STATE_PATH`, which `ui_mcp.sh` takes in place
of the tier's shared jar), so it can swap the file under a running server without touching the
session other sessions read.

### `--check` asks Authelia, never the clock

The expiry stamped in the state file is a claim, and the two come apart in exactly the cases
that matter: restarting Authelia or rotating `authelia_secret` invalidates every live session
while the local timestamp reads valid for weeks.

So `--check` calls `/api/state` and requires `authentication_level >= 1` — Authelia answers HTTP
200 with level 0 to a cookie it no longer honours, so neither the status code nor the timestamp
can stand as the verdict. An unreachable portal counts as invalid: minting needs the same network
the browsing does, so there is nothing useful to do with a session that cannot be confirmed.

`/api/state` does not apply the `inactivity: '5m'` limit. Only a page load does, and it ends an
idle session. The two_factor session is not remembered, so that limit binds it. `--check
--two-factor` therefore loads a two_factor page before it reads `/api/state`, and `ui_mcp.sh
--two-factor` mints when that check fails. It does not mint on every launch, because Authelia
accepts each TOTP code once. A mint whose code Authelia refuses exits 1 and leaves the state file
as it was.

### Going through Traefik is not a shortcut, it is the only path

Hitting a ClusterIP directly reaches only pods on the node you run from: the baseline
NetworkPolicy admits the two cni0 gateways alone (`netpol-baseline/defaults/main.yml:41`), and
host-to-remote-node traffic SNATs to flannel.1, which is not listed. `kubectl port-forward` does
not route around it either — the read-only ServiceAccount is denied `create pods/portforward`.

### The regression suite

`uv run pytest -m ui` (`scripts/diagnostics/tests/ui_smoke/test_ui_smoke.py`) drives this same MCP server over
stdio, so a break in the wrapper's DNS pin, session minting or launch config fails a test rather
than silently degrading a Claude session. The `ui` marker is deselected by `addopts`, because
these tests need the host's age key, LAN reachability and a browser — none of which a GitHub
runner has.

Pin the **exact** page title when adding a service. Several apps carry their own login behind
Authelia (`FreshRSS` lands on `/i/`, karakeep on `/signin`), so a
substring like `FreshRSS` also matches `Login · FreshRSS` and scores a broken app green.

**The title is read back after the page settles, not taken from the navigate report.** A
single-page app can pass through a title of its own before applying its configured one —
homepage momentarily reads `Homepage` before `My Awesome Homepage` — and the report captures
whichever moment load-complete caught. A single read fails a service whose title is correct
half a second later, and looks like a rename.

Two retries in `McpClient` absorb transients rather than reporting them, and
`test_ui_smoke_helpers.py` holds a pass/fail pair for each. `evaluate` retries a reply that
carries the echoed code and no `### Result` block; `settled_title` re-reads the title until
it matches, then returns whatever it last saw so a genuine rename still reaches the
assertion.

### The Grafana panel tier

`test_grafana_dashboard_renders_its_panels` goes one step further for Grafana alone: it logs
in and counts the panels a dashboard actually drew. A title check cannot do that, and the
gap is the reason the tier exists: 19 Angular panels were provisioned to a Grafana that had
dropped Angular and rendered nothing behind a 1/1 pod.

It authenticates through Authelia. Grafana is an OIDC client of the portal (issue #1374), so
the tier signs out of whatever session the browser profile carried, navigates to
`/login/generic_oauth`, and the Authelia cookie `ui_mcp.sh` already minted completes the
redirect chain. **No credential is typed.** It then asserts `/api/user` reports `claude-agent`
with the Viewer role, which is the half a 302 cannot prove: the forward-auth middleware redirects before
the backend is reached, so only the logged-in identity shows the OIDC round trip finished.
OIDC login is LAN-only: `root_url` pins the callback to `grafana.local.<domain>`.

**This tier is how a Claude session verifies a Grafana board.** A
`mcp__homelab-ui__browser_navigate` to `/d/<uid>/` lands on Grafana's own login page — the
admin form stays on as break-glass and as the intended public path — and getting past it by hand
means clicking "Sign in with Authelia" and then re-checking the panels anyway. The tier does
both in Python. Run it instead:

```bash
uv run python scripts/diagnostics/ui_login.py --check   # mint one first if this says expired
uv run pytest -m ui -k grafana                          # ~30s for the five enrolled boards
```

To cover a board that is not enrolled, add its `(uid, min_headers)` to `GRAFANA_DASHBOARDS`
in the same PR that changes the board — the list is deliberately hand-kept, so deriving it
from `files/dashboards/` is not the fix. Pick `min_headers` by enrolling with a deliberately
high number first: the failure names the count observed live (`drew N panel header(s),
expected at least …`), and N is what to pin. Enroll sparingly — the tier opens every board in
one browser, which is what the 2Gi limit below bounds.

`tests/leakguard.py` exempts the `ui` marker from its PATH shims, because the fixtures
decrypt SOPS before anything renders. Without that exemption every test in this file errors in
setup on `could not decrypt domain`, which reads like a missing age key rather than a stubbed
`sops`.

`grafana_panel_report.classify()` holds the judgement and is unit-tested without a browser.
Four things it separates:

- **A page that never mounted is retried, never reported.** Its signature is a URL still at
  the bare `/d/<uid>/` — Grafana rewrites it to `/d/<uid>/<slug>` once it has the dashboard —
  or fewer than 10 `data-testid` attributes. Grafana's own chrome is 27 to 53 of them, so a
  testid count alone reads a dashboard-shaped hole as a mounted page.
- **A row-only dashboard passes on rows.** `crowdsec-details-per-machine` is 4 panels, every
  one a `row`; it draws no panel header until a row is expanded.
- **A dashboard that drew *nothing* gets a second load before it is reported.** That same
  dashboard drew its 12 rows in 2.1s on 6 of 6 isolated loads and drew nothing as the fourth
  dashboard of a run in the same browser. Re-navigating cannot hide a
  real break — an empty dashboard is empty on every attempt. A **partial** render is never
  retried: some panels drawn and some missing is the finding.
- **`No data` is not an error.** Grafana marks an empty panel with the same testid it marks a
  broken one. Failing on the count flags every dashboard whose window is quiet — so the
  message decides. The cost is that a panel whose metric *died* also reads `No data` and
  passes here.

**Rendering these dashboards is expensive server-side.** The working set peaks at ~1084 MiB, so
the limit is 2Gi; 512Mi and 1Gi both OOMKilled Grafana. A pod in `CrashLoopBackOff` with nothing but 200s in its log is this, not a
fault — check `Last State` for `OOMKilled`.

### The `two_factor` services

An entry in `k8s/services.yml` with `auth_tier: two_factor`, such as code-server, n8n or
longhorn, turns the ordinary session away at the portal. Launching `ui_mcp.sh --two-factor`
mints a second, short-lived session and browses with it. The `-m ui` tests for those services
mint their own the same way. Neither asks for a code.

**Neither account may change most apps it opens.** An entry's `claude_access` key narrows both
accounts below the entry's tier, and
`k8s/roles/authelia/builder_lib/claude_rules.py:claude_rules` renders it into
Authelia's rules. A refused write answers 403. Make a change to such an app through its own
route: the repo, `land.sh`, or the scoped MQTT login for a Zigbee device.

**That tier logs in as `claude-ui`, not as the operator.** It is an Authelia user that exists
only for the headless browser, and both of its credentials — `authelia_claude_password` and
`authelia_claude_totp_secret` — are SOPS values, so `ui_login.py` derives the code rather than
reading one off a phone. The TOTP registration is seeded into Authelia's SQLite database by the
authelia pod's `seed-claude-totp` init container (`authelia storage user totp generate`), not
templated.

Deriving a code puts the second factor under the same age key as the first. The dedicated
identity makes that acceptable: the operator's enrollment is untouched, revoking Claude's reach
into those services is deleting one block from the rendered `users_database.yml`, and
rotating either credential is a `sops set` plus a deploy.

`ui_login.py --totp <code>` still accepts a typed code, as break-glass for a seeded secret that
has drifted from Authelia's own row.

The two_factor session also gets its own state file and is never a fallback for the default one:
`ui_mcp.sh` loads a jar unconditionally, so promoting it would put every `two_factor` app behind
every page load.

## `rootq` — root-only host state, read-only

`rootq` answers the questions a session without sudo used to guess at. It runs a root-owned
script through one `NOPASSWD` sudoers line, and its verbs come in two tiers:

- **Tier 1 prints no content.** `stat PATH`, `sha256 PATH` and `matches PATH REPO_FILE` take
  a file on an explicit allowlist, such as `/etc/netplan/*.yaml` or `/etc/cron.d/*`.
  `matches` exits 0 when the live file is byte-identical to
  REPO_FILE in your checkout. The shim hashes REPO_FILE, so root never opens it. Every verb
  refuses a credential path that matches `DENY`.
- **Tier 2 prints, redacted by default.** `nft`, `ufw`, `sshd`, `crontab` and
  `cat /etc/netplan/*.yaml` keep only the tokens their grammar makes provably plain, such as
  rule keywords, addresses, ports, paths and flag names. Every other value becomes a
  placeholder.

Anything not listed is refused. `rootq --help` lists the verbs and the allowlist. The agent
user has no sudo, so it runs `rootq-socket` with the same verbs, which asks a root helper
through `/run/homelab-rootq.sock` (#6350).
*The root inspector* below has the grant, its limits and how to
take it back.

## The root helpers' grants

Two narrow grants let a Claude session read or dry-run as root without general sudo: the
takeover check and `rootq`. The `hosts/components/claude-code/` host component ships both.
This section holds what each helper runs, what it prints, how to widen it and how to take
it back.

### The takeover check

`/usr/local/sbin/homelab-takeover-check` runs a D5 flip PR's pre-merge dry runs as root, behind
one `NOPASSWD` line in `/etc/sudoers.d/homelab-takeover-check`: `flux diff kustomization` or
the server-side `kubectl diff`, then the RBAC takeover census (issue #5494). The operator
granted it on 2026-10-17 ("Let's add those 3 to your allowed commands"). It exists on daniel-box
only, where `claude_code_takeover_check_enabled` is true.

- **What root runs:** `/usr/local/bin/k3s kubectl` and `/usr/lib/homelab/bin/flux`, the
  root-owned flux CLI that `homelab-tools` pins at the cluster's `flux_version`
  (`hosts/packages/homelab-tools/package.yml`). Every flag is written in the script. The only caller input that reaches either binary
  is a validated tag, and a path to a root-owned copy of the user's render.
- **What root never runs:** anything the invoking user can write, and Kustomize over the user's
  files. `kubectl kustomize` builds each tag as `SUDO_USER`, and root diffs only the built file.
  The census, which is the user's Python, runs as `SUDO_USER` through `runuser`.
- **Which diff a tag gets:** `flux diff` when the tag's own Kustomization carries `postBuild`,
  so Flux's substitution is exercised; `kubectl diff` otherwise. The wrapper finds that
  Kustomization by `metadata.name` in `flux/<tag>.yaml`. A `-snapshot`, `-verify` or `-deferred`
  directory has no flux file of its own, so its search runs over the base tag's file (#5575).
- **What it prints:** object names, field paths and exit codes. Full outputs stay in
  `/var/lib/homelab-takeover-check/<label>/`, mode 0700.
- **Who installs what:** daniel-box's host package ships the wrapper and the grant in one
  version, so the grant never names a missing command. The package depends on `homelab-tools`,
  whose builder refuses a flux tarball off its pin, and the updater installs both in one run.
  The wrapper creates the state directory.
- **To take it back:** set `claude_code_takeover_check_enabled: false`. The next package
  version drops the grant and the wrapper. The state directory stays, because its per-label
  contents are not a list reconcile can name; remove it by hand. flux stays, because
  `homelab-tools` ships it.
- **To widen who holds it,** add to `claude_code_takeover_check_users`; one line per user.

### The root inspector

`rootq` reads root-only host state for a session that has no general sudo. It runs
`/usr/local/sbin/homelab-rootq` (`hosts/components/claude-code/files/homelab_rootq.py`) as root, behind one `NOPASSWD`
line in `/etc/sudoers.d/homelab-rootq` (issue #6323), which the host package ships. The operator approved the shape on
2026-10-25 and reviews the grant before it lands. It ships with the claude-code component,
on daniel-box and daniel-server. `claude_code_rootq_users` grants the operator's account
only, where fan-out batches and the operator's sessions run. The agent user stays without
sudo: the operator replaced its one sudo grant with a socket on 2026-10-10 (#4297), and
`NoNewPrivileges=yes` in `claude-rc.service` stops sudo there anyway. The agent reaches the
same script through a socket instead (*The agent's socket* below). The four files that decide
what the grant reaches, and the four that decide what the socket reaches, are on the
approval list the lander checks.

Everything rootq accepts is an explicit allowlist, and anything not listed is refused. The
list is deliberately minimal: the files and sources #6323's sessions needed. It grows only when
a need appears.

- **Tier 1 prints no file content.** `stat PATH` prints mode, type, owner, group, size and
  mtime. `sha256 PATH` prints the hash. `matches PATH REPO_FILE` exits 0 when the live file is
  byte-identical to REPO_FILE in the caller's checkout, and 1 when it differs. The shim
  (`hosts/components/claude-code/files/rootq.sh`) hashes REPO_FILE as the caller and passes only the hash. Root therefore
  receives `matches PATH HEX` and never opens a caller-named file. The shim refuses a REPO_FILE
  that is absolute, holds `..`, or resolves outside the checkout.
- **Tier 2 prints, from fixed sources only:** `nft list ruleset`, `ufw status verbose`,
  `sshd -T`, `crontab -l -u root`, and `cat` of `/etc/netplan/*.yaml`. Every argv is written
  in `hosts/components/claude-code/files/homelab_rootq.py:COMMANDS`, and no caller flag
  reaches any of them. There is no general `cat`.
- **Which paths:** `hosts/components/claude-code/files/homelab_rootq.py:PATHS` lists the
  files tier 1 takes, as a directory plus a glob over one file name, and `CAT` lists the ones
  tier 2 prints. A path must resolve to itself, so a symlink, `..` or `//` is refused. Every
  directory above it must be root-owned and writable by root alone. It must also miss every
  pattern in `DENY`, an independent second layer. `/var/lib/gitops-deploy` is not listed,
  because `sys_user` owns it and the caller already reads it. Each entry matches a file the
  caller cannot read without root: the netplan files are 0600, `/etc/ufw/user.rules`, `user6.rules` and the k3s
  units under `/etc/systemd/system` are 0640, and `/etc/cron.d` is 0700.
- **rootq refuses every DENY path, for every verb.** It tests DENY before it resolves the
  path, so a DENY path gets the same refusal whether it exists or not.
  `/etc/rancher/k3s/manifests/` is denied as a whole, because it holds every staged role's
  `secret.yaml`.
- **rootq cannot stat a file in the agent user's home**, which root does not own. The role therefore makes `~/.config/gh` and `~/.config/homelab-ui`
  0710 under `claude_code_agent_operator_read`, so the operator account stats the 0600 token
  and login files as the operator, without listing either directory or reading either file.
- **What it prints:** output that matches `REFUSE`, such as a private key, a bearer token or a
  webhook URL, is withheld whole. The rest is redacted by default. A value prints only when it
  matches one of the token classes the script defines in one block, such as a number of up to
  seven digits, a duration, an address, a port, an interface name, a path under a standard
  root, or a keyword of the printing program's grammar. Under a key whose name could name a
  credential, such as `pass`, `pin`, `auth`, `key` or `token`, the value is always replaced,
  digits included. A crontab command keeps its binary, flag names and paths, and every other
  argument becomes `<arg>`. A line with no key, list or cron structure becomes `<line>`.
  Output stops at 256 KiB.
- **To expand it:** a new tier-1 path needs a `PATHS` entry, a must-pass case and a
  must-refuse neighbour case in `hosts/components/claude-code/tests/test_rootq.py`: a sibling the new entry still does not
  admit. A new tier-2 source also needs a structural argument, written at `CAT` or `COMMANDS`,
  for why the filter redacts its grammar cleanly, with must-pass and must-redact cases in
  `hosts/components/claude-code/tests/test_rootq_redaction.py`.
- **To take it back:** remove the rootq and socket entries from
  `hosts/components/claude-code/component.yml`. The next package version drops the socket, the
  sudoers file, the shim and the script.

#### The agent's socket

The operator approved this on 2026-10-29 (#6350). `homelab-rootq.socket`
(`hosts/components/claude-code/templates/homelab-rootq.socket.j2`) listens on `/run/homelab-rootq.sock`, mode 0660, group
`homelab-rootq`, with `Accept=yes`. For each connection systemd runs the root helper
`hosts/components/claude-code/files/homelab_rootq_socket.py`, installed as
`/usr/local/libexec/homelab-rootq-socket`, through `homelab-rootq@.service`. The agent runs
`rootq-socket` (`hosts/components/claude-code/files/rootq_socket.py`, the same verbs as `rootq`). `agent_access.yml` puts
each present agent in the group. The group is the whole grant, because the helper checks no
uid.

- **The helper adds no allowlist of its own.** It reads one line, `VERB [PATH [HEX]]`, of at
  most 4200 bytes within 5 seconds, and refuses anything else before rootq runs: a verb outside
  `hosts/components/claude-code/files/homelab_rootq_socket.py:ARITY`, a wrong argument
  count, a non-ASCII byte, a PATH holding an empty, `.` or `..` component, and a `matches` hash
  that is not 64 lowercase hex. It then runs `/usr/local/sbin/homelab-rootq` by absolute path
  with an argument list, a fixed environment and stdin closed, never a shell. Whether a PATH is
  on the allowlist is rootq's decision, so the caller gets rootq's own refusal text. The
  helper's own refusals use the same `refused: ...` text and exit 2.
- **The answer is one JSON line** with `exit`, `stdout` and `stderr`, because a socket carries
  no exit status. `rootq-socket` fails with 70 on an answer that is missing, truncated or not
  that object, and with 69 when it cannot connect.
- **`matches` sends a hash, never a file name.** The client hashes REPO_FILE as the caller, with
  the shim's checks, and sends `matches PATH HEX`.
- **The service keeps the host's network namespace.** `nft list ruleset` and `ufw status
  verbose` read it, and a `PrivateNetwork=` would print an empty ruleset instead of refusing.
- **A session sees the group after `claude-rc.service` restarts.** Group membership reaches a
  process at its start. The weekly `claude-rc-restart.timer` restarts the service, or the
  operator restarts it, and an older session gets exit 69 from `rootq-socket` until then.
- **The approval list covers the socket's four files.** #6350 expected the sudo grant's
  entries to cover it, and they cover only the script. The helper, the client and the two unit
  templates are listed in `hosts/components/claude-code/templates/claude-land-approval-paths.j2` and in `FLOOR` in
  `hosts/tests/claude_code/test_claude_lander.py`.
- **To take it back:** remove the four socket entries from
  `hosts/components/claude-code/component.yml`, and the socket group from the `groups=` line of
  `hosts/components/claude-code/templates/claude-agent-setup.sh.j2`. The next package version
  drops the socket, its units, the helper and the client, and `claude-agent-setup` drops the
  agent from the group. The operator's sudo path is untouched.
- **How to apply it:** a new version of the host's package, which the host's updater installs.

## `promtool`, `amtool`, `pint` and `lokitool` (`scripts/validate/alert_tools.sh`)

The `validate-alert-rules` prek hook (`scripts/validate/alert_rules.py`) checks the alert
plane with Prometheus's and Alertmanager's own parsers. It renders the observability role and
runs `promtool check config --syntax-only` on the rendered `prometheus.yml`, `promtool check
rules` and `promtool test rules` on the role's rule files and their tests, and `amtool
check-config` on the Alertmanager config. It runs `pint --offline lint` on the rule files
with `scripts/validate/pint/offline.hcl`, which requires every alert to carry a `severity` of
`critical`, `warning` or `info`. It also fails a render that lost a Go template
expression from `k8s/roles/observability/templates/config/alertmanager.yml.j2`, which `amtool` cannot see. Before the tools
run, it holds the rule files to the conventions `promtool` does not check: each group listed
in `observability_rule_groups`, a literal `severity`, a `service` that is literal, taken
from M2's workload-service join with its `unmapped` fallback, or taken from one scrape job
whose every target sets it, one `Watchdog` at most,
no `${`, a test case firing every alert, and a zero-series case per rule file.
`scripts/validate/alert_conventions.py` lists each rule in its docstring.

The hook runs the tool calls in parallel, one per CPU. It splits each rule-test file into
parts by test group, because `promtool` runs a file's groups one after another
(`scripts/validate/validate_lib/rule_test_parts.py`). A failing part is reported under its
source file with the 1-based numbers of the groups it held. To rerun them by hand, run the
source file whole.

The hook also checks the `loki-homelab` ruler's LogQL rules in
`k8s/roles/loki-homelab/files/rules/`. It runs `lokitool rules lint --dry-run` on each
file, which parses every expression. It fails when the files, `loki_homelab_rule_groups` and
the rendered `loki-homelab-rules` ConfigMap's keys disagree, because a file the list does not
name never reaches the ruler. LogQL has no `promtool test rules` counterpart, so the
conventions above do not apply to these files.

`scripts/validate/alert_tools.sh` provisions `promtool` and `amtool` at the tags of the
role's `observability_k8s_prometheus_image` and `observability_k8s_alertmanager_image` pins,
`lokitool` at the tag of `loki-homelab`'s `loki_homelab_k8s_image` pin, and `pint` at the
`pint_version` it pins itself, which a Renovate regex manager bumps. It installs them into `alert-tools/` under the git common dir (`git rev-parse
--git-common-dir`). Every worktree of a clone shares that cache. The first run in a clone
downloads about 180 MB, and a later worktree of the same clone downloads nothing. To run a
tool by hand, pass it through the script: `scripts/validate/alert_tools.sh promtool test rules
<file>`. CI's `hooks` job provisions the tools, then runs `alert_rules.py --prove-red`, which
shows each tool rejecting its bad fixture under `scripts/validate/tests/fixtures/alert_rules/`.

pint's live checks query a Prometheus, which CI cannot reach, so they run by hand. To check
that every series a rule reads exists in the live Prometheus, run this on a cluster node:

```bash
scripts/validate/alert_tools.sh pint --no-color --config scripts/validate/pint/live.hcl \
  lint k8s/roles/observability/files/rules/
```

`live.hcl` reaches Prometheus by its pinned ClusterIP, `observability_prometheus_cluster_ip`,
which answers from either node. It sets `required = true`, so an unreachable Prometheus fails
the run instead of printing a warning. pint reports a metric Prometheus has never held as a
`promql/series` bug, which also fails it.

Some selectors match nothing in a healthy cluster, and the rule carrying one names it in a
comment above its `- alert:` line. `FluxSuspended` in `flux.yaml` carries
`# pint disable promql/series(<selector>)`, because kube-state-metrics exports the `suspended`
label only while a Kustomization is suspended. The comment exempts that exact selector, so a
misspelled metric name still fails the run. pint reports a disable comment that matches no
selector as an `invalid comment` warning. `WorkloadServiceUnmapped` in `k8s-workloads.yaml`
uses `# pint rule/set promql/series ignore/label-value service` instead, for a label value
that a healthy cluster never holds.

## Hooks

Each hook's module docstring under `.claude/hooks/` is the full record of its rules. This
section is the summary a reader needs before opening one.

`run-hook.sh <name> [--project] [--ask-on-cd[=<guards>]]` is the shell entry point every
registration goes through (#3278): one interpreter pin, three postures selected by flags. A
hook's `.py` carries its own `# gen-hooks: register` block, and `args:` there holds the flags.
`scripts/dev/gen_hook_settings.py` renders that block as
`"$CLAUDE_PROJECT_DIR"/.claude/hooks/run-hook.sh <stem> <args>`.

Each session runs the hooks its own checkout carries (#3394). Claude Code sets
`$CLAUDE_PROJECT_DIR` to the directory the session started in, which is the worktree root for
a worktree session. A registration naming an absolute path into the primary checkout breaks
when the worktree is cut from a fresher `origin/master`: `/bin/sh` exits 127 on the missing
script, and the tool call runs with the guard skipped. The `--project` posture still runs the
hook from the primary checkout's directory, so a fresh worktree needs no `.venv` of its own.

The two PreToolUse guards, `bash-pretool` and `block-protected-edits`, take a different posture
on a failed `cd`, through `--ask-on-cd`. `run-hook.sh --ask-on-cd` emits an **ask** naming the
guards that did not run, because a bare exit 0 from a deny guard is an allow (#2171). The guards
also deny when the runner itself is gone (#3887): a session outlives its starting worktree's
deletion, and `/bin/sh` then exits 127 on every hook, which the harness treats as non-blocking.
The generator appends `scripts/dev/gen_hook_settings.py:GUARD_SUFFIX` to each `--ask-on-cd`
registration. That suffix exits 2 with a stderr reason when `run-hook.sh` is not executable, and
passes every other exit through. The other hooks keep the non-blocking error, because exit 2 on
`Stop` would keep the session working forever.

The posture with no flags exits 0 when its hook crashes, and it keeps the cause. On a non-zero
exit it prints `{"systemMessage":"[<name>] failed: <last stderr line>"}`, which reaches the
operator. The hook's own stdout passes through either way. Every message a hook hands the
harness opens with `[<hook>] `, built by `.claude/hooks/_hook_common.py:tagged`.

### `bash-pretool` (PreToolUse, Bash)

It *decides nothing itself*. It is the one process that runs the Bash arms:
`block-protected-bash`, `block-footguns`, `inject-nested-docs` and `uv-python`. One interpreter start serves all of them, since each imports
`_hook_common` and `claude_guard.segment` (#2394). The `auto-approve-readonly` arm lives in the
dotfiles `claude_guard` package as `readonly.py` (dotfiles #628).

Each arm runs under its own `try/except` and contributes a `(decision, reason)` pair or
nothing. `bash-pretool.py` then merges them the way the harness merges separate hooks — `deny`
over `ask` over `allow`, the earliest arm at the winning level keeping the reason — and emits
one `hookSpecificOutput` carrying both that decision and `inject-nested-docs`'s
`additionalContext`. An arm that raises loses its own verdict and keeps the others. It names
itself twice: its traceback goes to stderr, and the one line
`[bash-pretool] arm <arm> raised <Exc>: <msg>` opens that `additionalContext`. The harness
drops stderr from a hook that exits 0, so the line is how the model learns a guard was skipped.

`uv-python` (an arm since #3286) rewrites rather than judges. It runs LAST, so every decision arm
still reads the command the session typed.

Auto mode takes no rewrite (#9004). Its classifier reviews the call before the hook runs and
refuses any call whose input a hook then changed. So in auto mode a `uv-python` rewrite becomes a
`deny` whose reason names the rewritten command. The retry sends that command, which `uv-python`
leaves as it is.

The rewrite rides in the same `hookSpecificOutput` as the verdict. Per the Claude Code 2.1.267
bundle, a `deny` drops the `updatedInput` and the call keeps the text as typed, an `ask`
carries it so the prompt is about the rewritten command, and a rewrite with no verdict takes
the plain rewrite path. The harness flattens every PreToolUse hook's output into one
`{deny, ask, allow, updatedInput, additionalContext}` before deciding, so one hook emitting
both keys is indistinguishable from two hooks emitting one each.

### `block-protected-edits` (PreToolUse, `Edit|Write`)

It *denies* direct edits to SOPS-encrypted files like `secrets/secrets.yml` (use `sops` /
the `/add-secret` skill) and to a generated page, meaning any file carrying a
`generated_from:` banner.

### `block-protected-bash` (a `bash-pretool` arm)

It applies the same two rules on the surface auto mode actually uses. `block-protected-edits`
matches `Edit|Write` only, and auto mode instructs file changes through `sed`, here-documents and
short scripts, so `sed -i … secrets/secrets.yml` reached a bare permission prompt with
nothing saying the file was encrypted. A write here becomes an **ask** carrying `classify()`'s
reason — never a deny, because the path extraction is a heuristic over command text and a wrong
extraction must not block work. Each written path is classified against the checkout that owns
it, as `block-protected-edits` does, not against the session's cwd.

It **denies** a write from a read-only agent: one whose frontmatter in `.claude/agents/` sets
`read_only: true`, matched against the payload's `agent_type`. The arm denies a redirect into a
file outside `/dev/`, `/tmp/`, `/var/tmp/` and `~/.cache/claude/`. It then judges every command
the text runs against an allowlist. The allowlist is
`.claude/hooks/hooklib/read_only_commands.py` for ordinary commands, and a read-only set of git
and gh verbs such as `git log`, `git branch -a`, `gh pr view` and a `gh api` GET. A command the
allowlist does not name is denied, so a read it lacks costs the agent one rephrased command.
`.claude/hooks/tests/bash_guards/test_block_protected_bash_read_only.py::test_read_only_agents_run_only_what_the_hook_allows`
judges every command a read-only agent's file names in backticks the same way, and fails on a
refusal the file does not mark with `(refused` after the span. The arm reads past wrappers such as `timeout`, `xargs` and `uv run`. It judges the body of a `$( )`
and an `ssh` remote command as commands of their own. The reviewer agents and the skeptic read
text that any GitHub account can write, such as PR bodies and upstream release notes, so the
arm narrows what their Bash can write (#4617). It is defense in depth, not a guarantee: five
bypasses are known (#4680). Their descriptions therefore say they are report-only by
instruction, and no longer claim to be read-only. The structural fix is an agent without Bash, or one running under a
user that cannot write the repo.

A Bash write that leaves an isolated session's worktree is **denied** by the dotfiles
`claude_guard` package, not by this hook (`checks/worktree_escape.py`, moved there by #2818).
`isolation-guard.sh` covers `Edit|Write` only, so `cd /home/ubuntu/server && python3 - <<'EOF'`
could write into the primary checkout and park `homelab-checkout-sync` (#1419). The
check reads nothing this repo owns, so it runs from `guard-pre-tool-use.sh` in every repo.

`block-footguns` splits with the same segment parser through `_hook_common.split_stages` (#2134),
so a newline separates stages for it too, and a here-document body is never one. On text it
cannot split, it asks when the command names a binary one of its rules keys on and stays silent
otherwise. The allow-side classifier keeps its own splitter: the package splits `cmd &>/dev/null`
at the `&`, which would turn a redirect the classifier allows into a background job it refuses.

### `inject-nested-docs` (a `bash-pretool` arm)

It *adds context* and never makes a decision. A role's `CLAUDE.md` and a `.claude/rules/*.md`
load only when Read/Edit/Write touches a matching path. A `cat`/`sed -n` through Bash — the form
auto mode instructs — loads neither (#2125). `.claude/hooks/inject-nested-docs.py` reads the paths a
command names, returns each ancestor `CLAUDE.md` and matching rule as `additionalContext` once
per session, and logs the row to `.claude/logs/instructions.log` as `bash_path_match` so the
same log grades it. Every checkout writes that log in the primary checkout, because a log in a
worktree is deleted with the worktree. `instructions_log_path` in
`.claude/hooks/_hook_common.py` finds the primary checkout through `primary_checkout`, the
parent of `git rev-parse --git-common-dir`. A doc the hook cannot fit arrives as its HEAD up to the budget, then the
headings of the sections the head cut off, then a read pointer: the harness persists a longer
`additionalContext` to disk and hands the model a preview stub instead. The payload has a
character limit and a line limit. A doc is weighed against what the preamble leaves of them,
less its own `===== <doc> (applies to <trigger>) =====` header. The first line of the
`--report` output below prints both pairs of figures, computed from the hook's own constants.
No CI check holds a doc under that effective budget, by the operator's ruling on #2826. The
report prints each doc's margin under it, and a head's notice states the doc's own budget
rather than the payload limit (#3245). A head's log row carries `form=head` before its
`bytes=` field, and `fact_status.py report` ranks the heads by those rows, so a trim can start
with the long doc sessions read most.

`uv run --no-sync python .claude/hooks/inject-nested-docs.py --report` lists every instruction
file the hook serves. It prints one row per tracked `CLAUDE.md` other than the root one and per
`.claude/rules/*.md`, with the doc's size, its margin under each limit, and whether the hook
delivers it `whole` or as a `head`. Rows run tightest margin first. A `CLAUDE.md` is measured at
its own directory, the shortest header the hook can build for it, so `head` holds on every
trigger. A rule is measured at the shortest tracked path its `paths:` globs match, and reads
`none` when they match nothing. A `whole` row within 200 characters or 10 lines of a limit is
marked `near`. The last line is the root `CLAUDE.md`'s line count, which the hook never injects.
The report reads no stdin, writes nothing and exits non-zero on any error, because `__main__`
dispatches it before the hook's error swallow. Two heads in one command do not share the
payload: the first head takes what the whole docs leave, and the second defers to a later
command that names a matching path. `docs_for` lists a `CLAUDE.md` before the rules, so a role
doc that grows into a head defers `facts.md` or `python-layout.md` in the same command.

The head spends the budget on text a session acts on without a second read: a role doc opens
with its generated `## At a glance` block and its operative rules (#2650). It cuts at a heading
rather than mid-section, and the trailer names up to 40 headings it did not reach. The budget
cannot grow, because the remote-control wire path truncates at 8,000 chars / 200 lines. Both
budgets are the payload's, not one doc's, so a head that fills the payload defers the next doc
to the next command.

Each session or subagent has a byte budget, `SESSION_BUDGET_BYTES` (8,000) (#7899). The hook
charges every byte it injects to that budget: the preamble, the newlines between blocks and
every block, whatever its form (#8998). It inlines role `CLAUDE.md` files and editing rules,
whole or as a head, while their blocks fit what is left. After that, a doc arrives as its
outline: its headings and a read pointer, logged `form=outline`. The hook records an outlined
doc as injected, so it does not return when budget frees. The rules in `ALWAYS_WHOLE`,
`secrets.md` and `generated-docs.md`, are charged but never outlined, because a read-only grep
is where the secrets rule matters. Only a session's first injection carries the full preamble;
later ones carry a one-line tag. The payload arithmetic still charges the full preamble, so
the `--report` budgets do not depend on it.

An editing rule arrives with a write, not a read (#2811). `secrets.md` is the one rule in
`READ_RULES`, the rules a read needs whole. Every other rule is injected only for a path the
command writes, as `block-protected-bash`'s `written_paths` finds it, or for every named path
when the command runs an inline interpreter such as `python3 -`. Rules are not dropped from
Bash entirely, because writes to rule-scoped paths also go through Bash and nothing else would
deliver the rule there. A rule skipped on a read is not recorded as injected, so the first
write still gets it. `facts.md` waits for a write, because a reader follows a citation the
same way without its grammar. A rule in `POINTER_RULES`, `generated-docs.md`, gets one pointer
line on a read, logged `form=pointer`. The hook records the pointer under its own state key,
and `loaded_by_harness` skips a `form=pointer` row, so the first write still inlines the rule
whole. The 2026-11-18 audit measured why: `facts.md` fired 27 times and `generated-docs.md` 39
times in a week of reads, about 180 KB for the second alone.

A subagent gets each doc once more (#2192). Its payload carries the parent's `session_id`, so
the hook keys its once-only state on the `agent_id` as well. It also tags that subagent's log
rows `agent=<id>`, so a row the subagent caused never suppresses the parent. A small doc that no
longer fits the budget left by earlier docs in the same command waits for the next command.

A context can hold docs its state key never received. Three cases reach the hook with no state
file:

- A fork subagent inherits its parent's context under a fresh `agent_id`.
- A resumed session gets a new session id, and its transcript copies the earlier id's records.
- A session runs on after a reboot, which empties `/tmp`.

For such a context, `inherited_state` reads the context's own transcript once: the payload's
`transcript_path`, or `<session>/subagents/agent-<id>.jsonl` for a subagent. Every
`[inject-nested-docs]` block found there counts as sent.
`.claude/hooks/_transcript_docs.py` follows a fork's `fork-context-ref` record into the parent
transcript, up to the last record the fork inherited. It also drops what a `compact_boundary`
discarded. The 2026-11-11 to 2026-11-18 transcripts held three repeats, two from forks and one
from a resume (#9015).

A path inside a git object resolves too. `git show origin/master:k8s/roles/foo/
tasks/main.yml` names a path only after its `<ref>:` prefix is stripped, (#2651), a common read form in review sessions and subagents. `path_tokens` emits both
the whole token and the part after its last `:`, and the existence check keeps whichever is
real. A `file:line` token is unaffected: what follows its last `:` is a line number carrying
no `/`.

The hook does not filter quoted text. A path named only inside quoted text or a here-document
is sometimes a real read (`bash -c '…'`, `ssh host '…'`).

### `block-footguns` (a `bash-pretool` arm)

It *denies* a growing set of commands that return a plausible wrong answer rather than an error,
each with a deterministic signature and a recorded incident. One of them: `kubectl rollout
restart`, which the read-only ServiceAccount is Forbidden from and which prints success anyway.
The docstring of `.claude/hooks/block-footguns.py` is the full list.

Four rules that key on a host tool or on GitHub rather than on this repo moved to the dotfiles
`claude_guard.footguns` module (dotfiles #628), which the user-level PreToolUse hook runs in
every repo: `grep -Z`/`-z` where grep is `ugrep`, a bare `git stash pop`/`apply`, a
self-matching `pgrep -f` and a partial `security_and_analysis` PATCH.

### `block-batch-full-suite` (a `bash-pretool` arm)

Inside a fan-out batch's worktree, it denies a pytest stage that names no test path, or whose
paths select more than `MAX_MODULES` test modules. A batch's local full-suite run was its
largest memory spike, and CI already runs the whole suite on every PR, so the batch names the
paths it changed instead. The docstring of `.claude/hooks/block-batch-full-suite.py` has the
measurement and the rule.

### `block-batch-push` (a `bash-pretool` arm)

Inside a fan-out batch's worktree, it denies a `git push` or a `gh pr create` whose destination
is not the batch's own branch, `worktree-fanout-<batch>`. The destination is the branch the
command names, through a push's `<src>:<dst>` or `--head`. With none named, it is the
checked-out branch or the branch's configured upstream. A PR on
another branch skips the batch's review and landing. Another repo's batch, such as a dotfiles
one, runs the arm alone: `scripts/dev/fanout_lib/hook_settings.py:batch_hook_settings` registers it
through `--settings`. The docstring of
`.claude/hooks/block-batch-push.py` has the rule and why it is a PreToolUse arm rather than a
git pre-push hook.

### `log-instructions` (InstructionsLoaded)

It appends one row to `.claude/logs/instructions.log` for each `CLAUDE.md` or
`.claude/rules` file that loads, with the load reason and the file's size. `inject-nested-docs`
adds its own rows to the same log. `fact_status.py report` reads the log to rank sections by
how often they load, and to total the instruction bytes each session loads.

### `session-health` (SessionStart)

On opening a session here, it prints a health banner. It is silent when all-green, read-only
and timeout-bounded. Its probes run at the same time, in `hooklib/sections.py`, under one
`TOTAL_DEADLINE_S` inside the hook's 15s budget. A probe still running at that deadline
prints a `⚠ … did not finish` line rather than nothing. The banner's problem lines come in three groups, in this order:

- **Service lines** (`.claude/hooks/hooklib/service_lines.py`): a down Prometheus scrape target.
- **Primary checkout line** (`dirty_primary_problems`): a **dirty primary checkout**.
- **Branch line**: origin/master moved on a file this worktree also changes, and the line names
  those files. Being behind alone prints nothing, because every fresh worktree falls behind
  within minutes; `.claude/hooks/_stale_probe_rule.py` still refuses a probe gate from a stale
  tree when one is run.

A failed import is loud and a failed read is silent. A module the banner cannot import (`lib.git`,
`lib.worktrees`) prints a `⚠ … is broken` line, and a failed `hooklib`
import is reported in the fan-out section below. A read that fails at run time, such as a
`git status` timeout or an unreadable marker file, returns no line, so a silent banner is not
proof of health.

The dirty checkout and the park stop every deploy in the fleet. A worktree session cannot
inspect either, because the isolation guard refuses a git command targeting the shared
checkout. The banner is the only place that cause reaches the session that pays for it.

The banner ends with a triage line of whole `probe.py` commands joined by `or`. It names
`landing` when the dirty-primary-checkout line is present, and `targets` and `health <svc>` when a scrape
target is down. A banner holding only the branch line gets no triage line.

More sections print whether or not anything is unhealthy, in this order: the prompt to label a
generated worktree name, merged worktrees ready to remove, the other live Claude sessions in
this repo, and fan-out worktrees running on another host. The hook derives the live-session
list from `git worktree list` and `/proc`, not from anything a session declares. A session
gets its own line only when its changed paths share one with this session's. The changed
paths are a tree's branch diff against `origin/master` plus its uncommitted and untracked files.
The line names the shared paths. The rest fold into one count line.
`uv run python .claude/hooks/session-health.py --sessions` lists every live session with its
changed paths.

The hook cuts its whole output to `BANNER_BUDGET_BYTES` (2000) and counts the lines it cut.
Claude Code shows only a 2 KB preview of a longer SessionStart output, and the order above puts
the lines that ask for an action ahead of the lines that only inform.
The fan-out section names a batch only within a day of its launch. Older batches whose
worktree `fanout.py place clean` never removed fold into one count per host, so a run nobody
cleaned stops listing its batches in every session.

The hook prints SessionStart's JSON form, which splits its output by reader.
`hookSpecificOutput.additionalContext` carries what the agent acts on: the health banner, the
other live sessions and the unlabelled-worktree prompt. `systemMessage` carries the operator's
housekeeping, which the model never sees: the removable worktrees and the fan-out section.
A failed `hooklib` import is reported in the fan-out section, so it reaches the operator only.

### `fanout-stop` (Stop)

It keeps a headless fan-out batch working until the batch names a PR or a blocker. It acts only
in a batch worktree, as `_hook_common.batch_tree` decides, and prints nothing everywhere else.
A batch worktree is a `fanout-<batch>` worktree that holds `.fanout/brief.md` or that git locks
with the batch's unit name; `fanout_lib/launch.py` writes both. The lock sits outside the
worktree, so a batch that deletes its brief stays a batch. There it *blocks* a stop whose final message carries neither a PR URL
nor a line starting `needs input:` or `failed:`, and its reason names the open item. A counter
in `.fanout/stop-blocks` caps it at three blocks per batch.

The cause is how `claude -p` ends: a turn that ends in text with no tool call ends the process,
and Opus progress reports (for example, one announcing that the PR comes next) sometimes end
the turn (issue #2816). Under `claude -p` the Stop hook fires, and a `block` continues the session.
`fanout.py place status` reads the same two patterns from the
same final text. A batch reads `done` only with a PR URL, `needs-input` with a blocker line and
`no-pr` otherwise.

## Worktree sessions

The long form of the worktree rules in `CLAUDE.md` → *Parallel Claude Sessions*.

Name the worktree the branch slug you want. `containers-role-cleanup` gets a readable branch and
`cleanup` doesn't. `EnterWorktree` names the branch `worktree-<name>`, and the desktop app
names the branch of a worktree it makes `claude/<name>`. Accept either name: renaming the
branch afterwards only detaches it from the worktree git has registered. `findings.py claim`,
`land.sh` and `~/.claude/hooks/prune-worktrees.py --check` take both.

The Claude Code binary refused 412 Bash commands as "too complex to verify" in the 7 days to
2026-10-31, at a cost of one turn each (#6732). Literal commands joined by `;`, `&&` or a pipe
pass, and so does a redirect to a literal path. Two habits avoid most refusals:

- Drop `echo rc=$?`, because the Bash tool reports a non-zero exit itself.
- For a throwaway script, Write it to a literal `/tmp/<name>.py` path and run that file.

A refusal can quote a `gh --jq` template such as `\(.number)`. Every measured one sat inside one
of the constructs the root lists, so remove the construct. To avoid the question, build the row
with `[…] | @tsv` instead of `\(…)`.

A headless `claude -p` batch runs without isolation and draws none of these refusals.

## `auto-mode-bridge` internals

The places auto mode and this repo have to talk (`PostToolUseFailure` and `PostToolUse`, both
Bash, both for a `git push` only).

Both registrations carry `if: Bash(git push*)`, so the harness spawns the hook only for a push.
The gen-hooks grammar this repo shares with dotfiles accepts `if:` on the events the `if` row of
the *Common fields* table in the [hooks reference](https://code.claude.com/docs/en/hooks) lists:
`PreToolUse`, `PostToolUse`, `PostToolUseFailure`, `PermissionRequest` and `PermissionDenied`
(`scripts/dev/gen_hook_settings.py:IF_EVENTS`).

It grants no retry on a classifier **denial**. The one retry branch was removed on 2026-11-07,
after a week with no retry ledger in any session. On a **failure** it decodes only a
ruleset-refused `git push`, as the `push-rules` section describes.

It does **not** use `classifierContext`: that field is PostToolUse-only, so a failed command can't
carry one, and the standing facts (public repo, read-only kubectl SA) already live in
`autoMode.environment` and `autoMode.allow`, where the classifier reads them as configuration
rather than as unverified application context.

## Permission auditing

The reader is the `claude-permission-audit` plugin (`/audit-permissions`), installed globally
rather than vendored per repo. Claude Code's OTEL `tool_decision` events carry the data, and they
name the deciding authority (`config` rule, `hook`, `user`) instead of leaving it inferred. Both
hosts' Claude Code exports OTLP to their own node's collector hostPort (127.0.0.1:4317).

**The plugin loads in this repo.** `.claude/settings.json` must not disable it, because a disable
removes `/audit-permissions` from every session opened here and nothing in a session says so. The
plugin registers no hooks of its own: it ships the skill and the Loki reader, so enabling it adds
`/audit-permissions` and changes nothing else about a session.
`.claude/hooks/tests/hook_contract/test_project_settings_shape.py::test_no_plugin_is_disabled_here_without_a_reason_on_the_list`
fails if a disable for it comes back without a reason written here.

The events land in **observability's Loki** (`observability` namespace, Service `loki`), not in
`loki-homelab`. `probe.py loki-query` asks `loki-homelab` by default, and a
`{service_name="claude-code"}` query there returns a well-formed empty result that reads as "the
OTEL stream is gone." A query whose selector is `service_name="claude-code"` routes to
observability's Loki on its own, with a stderr line saying so. `--loki observability` asks that
store for any query, and an explicit `--loki homelab` with that selector is refused rather than
answered empty. `otelq logs` only ever asks the observability store.
