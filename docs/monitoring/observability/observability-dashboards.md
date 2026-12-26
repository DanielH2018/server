# Dashboards and Telemetry

Grafana shows the homelab's boards, and the `observability` role also collects Claude Code's metrics,
logs and traces. This page covers editing a board, the ways a panel can mislead or go blank, the
Grafana login, checking the telemetry pipeline, and splitting Claude spend by session kind.
`k8s/roles/observability/CLAUDE.md` holds the rules for editing the role.

No test says whether a board's figures are true. `tests/services/dashboards/` checks labels,
datasources and the Claude cost panels, and `tests/repo/_byte_rate_unit_row.py` and
`tests/repo/_claude_service_name_row.py` check byte-rate units and the Claude selectors. The
authority on what is provisioned is `k8s/roles/observability/builder_lib/grafana.py:dashboards`, the
board lists in `k8s/roles/observability/defaults/main.yml:observability_dashboard_folders` and the
JSON under `k8s/roles/observability/files/`.

## Seeding and round-tripping a board

To save a board you edited in the Grafana UI back to the role's JSON, run
`scripts/grafana/export_grafana_dashboards.py`. It runs `sudo k3s kubectl` inside the
`observability/grafana` pod, so expect a sudo prompt.

`Apps/qui-overview.json` is a hand import of
`https://getqui.com/examples/qui-grafana-dashboard.json`. To refresh it, download that file, drop
`__inputs` and `__requires`, set `id` to null, replace `${DS_PROMETHEUS}` with `EGdsQqhVk`, and write
it with `export_grafana_dashboards.py:dump`. Then redo the one hand edit: the *Collection errors
(5m)* panel reads `increase(...[5m])`, because upstream's `sum_over_time` adds up a cumulative
counter. The four tracker panels can be empty without a fault when qBittorrent holds no torrents.

## The container board reads kubelet's cAdvisor

`Infrastructure/docker-and-system-monitoring.json`, titled *Containers and system monitoring*, is the
one compact view of host totals beside per-container usage.

- CPU and memory select `container!=""` and group by `namespace, pod, container`. Do not group on
  `name`, which kubelet's cAdvisor sets to a containerd ID hash.
- Network selects `container="", pod!=""` and groups by `namespace, pod`, because the network
  namespace belongs to the pod sandbox.
- The host panels read node_exporter (`job=~"$server"`), because cAdvisor's `id="/"` network series
  counts a packet several times.
- **A k3s upgrade doubles a container gauge for about five minutes**, because the scrape copies every
  node label and the upgrade changes one. A container gauge takes `max by (namespace, pod,
  container)`, and a container count counts distinct containers.

## Eight ways a panel shows a number that is not true

Each of these sat behind a query that returned data.

- **The metric is not the thing.** `node_cooling_device_cur_state{type="Processor"}` stays at 0
  while an Intel chip throttles itself; `node_cpu_package_throttles_total` counts that. An NVMe
  drive's temperature is its `Composite` sensor, because another can be stuck. The CPU of a
  scraped process, `process_cpu_seconds_total`, is not the CPU of its host.
- **An exact label match drops what is named differently.** The desktop app reports as
  `service_name="claude-code-desktop"`. Match `service_name=~"claude-code.*"`, and compare the total
  with `claude_code_cost_usage_USD_total`.
- **The aggregate picks the harmless end.** `min()` over filesystems shows the emptiest one.
- **`count()` over `rate()` counts series.** A total over the time range is
  `increase(...[$__range])` as an instant query. Summing `increase(...[$__rate_interval])` over a
  chart's points changes with the panel's width. A legend's `sum` over a daily level adds the days
  together.
- **A ratio of raw `_sum` and `_count` is a mean since the process started.** Take the `rate()` of
  both. Traefik records a closed websocket as one request of its whole lifetime, under `code="0"`,
  so a response time leaves code 0 out.
- **Home Assistant's exporter has its own rules.** `hass_entity_available` is 0 for an unknown
  entity as well as an unavailable one. `hass_automation_triggered_count_total` rises twice per
  run. `hass_fan_speed_percent` keeps its last value while the fan is off.
- **`or vector(0)` turns a dead scrape into a zero.** Where a zero would mislead, use
  `or 0 * count(<a series the same scrape always has>)`.
- **Grafana fills in what the board leaves out.** With no thresholds set, a stat is green to 80
  and red above it, and a gauge runs from 0 to 100. An instant Loki query answers with one
  table, and a bar gauge draws only its last row unless `reduceOptions.values` is true.

## Two panels guard against an absent series

On `Apps/exportarr-arr-stack.json`, `Open health issues` reads `sum(...) or vector(0)`, because a
`*_system_health_issues` series is absent when an app is clean. `Download queue depth` reads
`max(<app>_queue_total) or 0 * max(<app>_system_status)`. exportarr emits no queue series when the
queue is empty. When it emits one, its value is the whole depth but its labels describe only the last
record, and `max()` drops them.

## `--enable-additional-metrics` does not gate the queue metrics

exportarr registers its queue collector for Sonarr and Radarr whether or not the flag is set. The
flag adds `sonarr_episode_monitored_total`, `_unmonitored_total` and `_quality_total`, at two extra
API calls per series per scrape. Only Sonarr's sidecar sets it, and
`tests/services/scraping/test_exportarr_sidecars.py::test_only_sonarr_enables_the_additional_metrics_collector`
holds that. It takes Sonarr's scrape from about 18 ms to about 400 ms.

## Two boards hold event logs

`Apps/media-downloads.json` shows what the media apps did, and `Security/crowdsec-bans.json` shows
each address CrowdSec banned. Both read lines the apps already write.

- The log panels read the homelab Loki, which keeps a line for `loki_homelab_retention`
  (`k8s/roles/loki-homelab/defaults/main.yml:loki_homelab_retention`). To keep these lines longer,
  add a `retention_stream` entry for their containers in
  `k8s/roles/loki-homelab/templates/config/loki.yaml.j2`, as the `k8s-audit` stream has.
- Sonarr and Radarr log no line for an import that worked, and no *arr app logs its health changes.
  The media board reads health from exportarr's `<app>_system_health_issues` series instead.
- The bans board holds visitors' addresses. Never copy a row into an issue, a pull request or a doc.

`tests/services/dashboards/test_event_log_boards.py` runs both boards' patterns over sample lines.

## Three ways a panel reads "No data" behind a resolving datasource

All three leave a healthy pod, a passing `-m ui` suite and a blank panel.

- **A ported board's label names are not this cluster's.** CrowdSec here exports no `machine` label.
  A `label_values(up, machine)` variable that returns nothing interpolates empty into every panel.
  The boards key on `instance`, and no CrowdSec job attaches a `node` label.
- **`[1m]` against a 1-minute scrape returns nothing.** Every application job here sets
  `scrape_interval: 1m` (`k8s/roles/observability/templates/config/prometheus.yml.j2`), so a
  `rate()` or `increase()` over `[1m]`, or over `$__interval`, sees one sample.
    - **For a rate, use `$__rate_interval`,** which Grafana derives from the datasource's
      `timeInterval`. Its windows overlap, so a count per step would count one event in several
      points.
    - **For a count per step, use `$__interval` and set the panel's minimum `interval` to at least
      two scrape intervals.** The CrowdSec boards use `4m`, because at `2m` the sparse bucket
      counters read about a fifth low.

  `tests/services/dashboards/test_dashboard_queries_match_this_clusters_labels.py::test_every_step_window_holds_two_scrapes_is_clean`
  refuses a panel with a shorter minimum or none.
- **The right data in the wrong Loki.** Claude Code's logs are in the `loki` datasource (the collector
  exports to `http://loki:3100`), not `loki-homelab` (uid `bf4q19tuivta8e`). The deploy annotation on
  those boards reads `{job="syslog"}` and stays on `loki-homelab`, so one file holds both UIDs.

**A panel that is empty because nothing happened is not a defect.** CrowdSec emits `cs_buckets`,
`cs_bucket_instantiation_total` and `cs_bucket_overflowed_total` only once a bucket exists. To tell
that from a dead selector, ask whether the metric is absent over a range, not at an instant.

## A live datasource with a dead metric

**The `validate-grafana-dashboards` hook cannot see a panel whose metric nothing writes.** The
datasource resolves and the panel stays empty.

No board shows the B2 storage curve. monitor-bridge's `b2_storage` check sizes the bucket, and
`B2FreeTierHeadroomLow` pages its verdict. A curve would need a writer for the textfile collector. The
directory is `root:root 0755` and monitor-bridge cannot write it, so it would take a root host job.
`scripts/lib/b2.py` has a tested B2 session (`B2Session.list_files`). **Count file versions, not
current objects**: B2 bills hidden versions until the lifecycle rule clears them, so a sum of current
objects under-reports against the 10 GB cap.

## The host jobs board reads the textfile series the host rules read

`Infrastructure/host-jobs.json`, titled *Host jobs*, shows the series that host jobs write into
node_exporter's textfile directory, which `files/rules/host-checks.yaml` also reads. It has three
parts:

- **Textfile checks.** One row per `homelab_check_*` check, with its last verdict, the age of its
  timestamp, its `homelab_check_deadline_seconds`, and the age as a share of that deadline, which is
  the comparison `HostCheckOverdue` makes.
- **Host updater.** One row per host, with `homelab_host_reconcile_ok`, the age of the last successful
  update, the `dpkg --verify` mismatch count, the reconcile drift and the units still owed a restart.
- **Builder against hosts.** The versions the builder serves (`homelab_repo_published_info`), beside
  the version each host last applied (`homelab_host_applied_info`) and holds of each `homelab-*`
  package (`homelab_package_installed_info`).

Every query keys on the `origin` label, as the rules do. Each table query aggregates to its row key
before the `merge` transform joins the columns, because a bare selector splits one check across rows.
The board merges rather than joins in PromQL, so a host with no success yet keeps its row.

A check whose `.prom` file is gone has no row. Only the check's `*NotReporting` rule sees that.

## Grafana login through Authelia

**`GF_SERVER_ROOT_URL` names the LAN host, so only the LAN route can complete an OIDC login.**
Grafana builds its OAuth callback from `root_url` alone. **`grafana.<domain>` cannot complete one.**
That is why the admin login form stays on and auto-login stays off: the form is the public way in, and
the way in when Authelia is down. Moving `root_url` flips which route works, because both callbacks
are registered.

**The `with_groups` claims policy is required.** With the `groups` scope alone, a user in `admins`
logs in as `Viewer`, behind a green pod and a passing `-m ui` suite. To check a login's role, read
`/api/user/orgs`. Do not drop the claims policy. Three settings are written in both the
`observability` and `authelia` roles (`require_pkce`, the `groups` scope and that `claims_policy`),
and `tests/services/dashboards/test_grafana_authelia_oidc.py` holds them together.

**The client secret is one credential in two SOPS keys**, `grafana_oidc_client_secret` and
`grafana_oidc_client_secret_hash`, so rotate them together.

**UNVERIFIED: the admin form on the public route.** Nobody has checked that an admin-form login on
`grafana.<domain>` lands somewhere reachable, since Grafana derives its redirect from `root_url`.
Checking it needs a TOTP, and the `homelab-ui` browser reaches only `*.local.<domain>`. Test it before
you rely on the public route.

## Why an idle stack is indistinguishable from a broken one

A healthy stack can carry one metric name, no logs and no spans for days. Check these before you debug
it:

1. **Telemetry config is read once, at session start.** A session that started before the config
   changed, or before the collector was up, exports nothing for its whole life.
   `/proc/<pid>/environ` does not show what a session uses. Compare the process start time with the
   settings file's mtime and the collector's start time:

   ```bash
   kubectl -n observability get pod -l app=otel-collector -o jsonpath='{.items[0].status.startTime}'
   ```

2. **An idle session emits only `claude_code.session.count`.** It is re-sent every export interval,
   so the collector's accepted-points counter climbs while carrying nothing useful.
3. **A resumed session gets a new `session_id`**, so a query pinned to the old id reads as dead.
4. **A host that exports nothing may be unable to log in.** Run `claude -p` on the quiet host before
   you investigate its collector. If it fails to authenticate, log in there; that is interactive and
   cannot be done from another host. After a probe, check logs first: metrics arrive later than logs.

So **do not diagnose this stack from counters alone**. `claude-otel-health` checks that the OTLP port
answers, and `OtelCollectorExportFailing` checks export failures. Neither can tell that nobody is
using it, and a no-data alarm would fire whenever daniel-box is idle.

## Verifying the pipeline in one command

A one-shot headless session exercises every signal end to end:

```bash
claude -p "Run the bash command: echo otel-probe-marker. Then reply with only the word: done" \
  --allowedTools Bash --model claude-haiku-4-5-20251001
```

Then read the three backends. They are published on the node's loopback, so `otelq` reaches them with
no setup:

```bash
otelq ready                       # expect 200 from loki, prometheus and tempo
otelq labels --name service_name  # expect claude-code and claude-code-desktop
otelq logs '{service_name=~"claude-code.*"}' --stream --since 1h --limit 5
otelq metric 'group by (__name__) ({__name__=~"claude.*"})' --rows
```

`otelq` ships with the workstation dotfiles, not with this role. On a host without it, curl the
ClusterIPs. Resolve them first, because they change on recreate:

```bash
kubectl -n observability get svc -o custom-columns=NAME:.metadata.name,IP:.spec.clusterIP
```

```bash
# Metrics — expect 4 names, not 1
curl -s http://<otel-collector>:8889/metrics | grep -v '^#' | sed 's/{.*//' | sort -u

# Logs — expect user_prompt / assistant_response / tool_decision / tool_result / api_request.
# The `query=` key and an explicit `start` are both required; omitting either returns empty.
curl -s -G http://<loki>:3100/loki/api/v1/query_range \
  --data-urlencode 'query={service_name=~"claude-code.*"}' \
  --data-urlencode 'limit=300' --data-urlencode 'start=<unix-nanoseconds>' \
  | grep -o '"event_name":"[a-z_]*"' | sort | uniq -c

# Traces — expect a claude_code.interaction root span
curl -s -G http://<tempo>:3200/api/search --data-urlencode 'tags=' --data-urlencode 'limit=5'
```

Healthy output after one probe session: metric names `session_count`, `token_usage_tokens`,
`cost_usage_USD`, `active_time_seconds`; the five content event types above, with `user_prompt`
carrying the prompt verbatim (`OTEL_LOG_USER_PROMPTS=1`); and one `claude_code.interaction` trace.

## Splitting Claude spend by session kind

`uv run python scripts/diagnostics/probe.py claude-spend [--since 7d]` prints Claude Code spend per
session kind. A launcher this repo owns sets `session_kind` on its sessions
(`scripts/dev/fanout_lib/telemetry.py:SessionKind`). The desktop app starts a session with no
environment, so coordinators and the operator's own desktop sessions have no `session_kind` label.

A session's cost is the peak of its cost counter inside the window, less the counter's last value
before the window (`scripts/diagnostics/probe_lib/claude_spend.py:cost_query`). `increase()` drops
each new session's first sample and reads about a fifth low over a day. A counter that resets inside
the window still loses a little. A window near Prometheus' retention counts a session's whole
lifetime.

The probe splits the unlabelled desktop sessions with a join on `session_id`. A session is
`desktop-coordinator` when Loki holds a `tool_result` from it, inside the window, for the
`coordinate` skill or the app's `start_session` tool
(`scripts/diagnostics/probe_lib/claude_spend.py:coordinator_logql`). Every other one is
`desktop-interactive`, including workers a coordinator started.

The join undercounts coordinators in two cases:

- A coordinator that called neither tool inside the window reads as interactive.
- A resumed session gets a new `session_id`, so its later spend reads as interactive until it calls
  one of the two tools again.

The split is therefore a Loki join: no `sum by (session_kind)` query separates the two desktop kinds.

## Why it works this way

- **2026-09-06.** The OIDC login shipped with `admins` as Viewer while every health check was green.
  The likely cause, not measured, is that Grafana reads the role from the ID token, which carries no
  `groups` by default.
- **2026-12-22.** Each main figure on three boards was worked out a second way, which found the eight
  faults above. One showed $387 of a day that cost about $1,300.
