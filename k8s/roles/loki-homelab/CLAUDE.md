# loki-homelab — the cluster log store (separate from observability's Loki)

Grafana Loki plus a Grafana Alloy DaemonSet
(`k8s/roles/loki-homelab/templates/alloy-daemonset.yaml.j2`) that ships every pod's logs to it.
Deliberately separate from the `observability` Loki (decision KL1,
`docs/archive/k3s-migration/slice-7-phase-d-loki.md`) — merging would give the
verbatim-prompts store this role's LAN route
(`k8s/roles/loki-homelab/templates/ingressroute.yaml.j2`), which it must not have.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=loki-homelab` gates the rollout
- **Images:** `grafana/loki` (`loki_homelab_k8s_image`), `grafana/alloy`
  (`loki_homelab_k8s_alloy_image`)
- **Route:** `loki-homelab.local.<domain>` (LAN only), no Authelia
- **Claim:** `loki-homelab-data` (no backup (StorageClass longhorn-nobackup))
<!-- /generated_from -->

- **A separate `ingressroute-push` router**
  (`k8s/roles/loki-homelab/templates/ingressroute-push.yaml.j2`) is daniel-pi's push-only door.
- **Persists:** `loki-homelab-data` (`longhorn-nobackup`, 5Gi) — logs, `744h` retention (`168h` for `{job="k8s-audit"}`, #8591); treated
  as bulky and reconstructible in spirit, so the retention window is the real bound, not backup
  (`k8s/roles/loki-homelab/defaults/main.yml:loki_homelab_storage_class`,
  `k8s/roles/loki-homelab/defaults/main.yml:loki_homelab_size`,
  `k8s/roles/loki-homelab/defaults/main.yml:loki_homelab_retention`).
- **The monitors that read from here:** the ruler's own rules and monitor-bridge's remaining
  LogQL check, the HA ban arm
  (`k8s/roles/monitor-bridge/files/checks/service.py:with_ha_ban`). A broken apply blinds
  the LogQL check without paging. The host crons'
  `status=` lines land here too, as the local record of each verdict.
- **Flux applies it.** Its `containers_list` entry is in `k8s/services.yml`, so nothing
  applies it by hand, and a merged change reaches the cluster when `promote`
  publishes and verifies the next bundle. Its image-bump PRs therefore draw no `land-wait` and no
  `probe.py health` run. traefik is flux-owned too, so the Kustomization lists it in `dependsOn`
  (`scripts/renderer/template_filters/toposort.py:_role_renders_traefik_crd`),
  and Flux applies this tag only after its Kustomization is Ready. The Loki Deployment is
  `Recreate` (`k8s/roles/loki-homelab/templates/deployment.yaml.j2`), so a change that rolls
  it takes log queries, pushes and the ruler down briefly.
- **Its rollout.** Its default `manifests_rollout: loki-homelab` and the `alloy` entry in
  `manifests_extra_rollouts` name the two workloads the renderer stamps with the restart
  checksum (`k8s/roles/loki-homelab/defaults/main.yml:manifests_rollout`,
  `k8s/roles/loki-homelab/defaults/main.yml:manifests_extra_rollouts`). The Kustomization's
  `wait` holds both rollouts (`scripts/renderer/renderer_lib/bundle.py:tag_kustomization`).
  `k8s_autodeploy: false` (`k8s/roles/loki-homelab/defaults/main.yml:k8s_autodeploy`) gates no
  apply: Flux applies every merged change. It still stops Renovate automerging the image bump.
- **Flux prunes the cluster-scoped RBAC.** Flux prunes by its own inventory, which holds the Alloy ClusterRole and
  ClusterRoleBinding, so dropping one
  from `k8s/roles/loki-homelab/templates/alloy-daemonset.yaml.j2` deletes it live at the next
  promotion. Deleting the Kustomization deletes them too, because the tag takes the default
  deletion policy (`scripts/renderer/renderer_lib/bundle.py:DELETING_SUFFIXES`).

## Notable

- **The renderer's restart checksum rolls each workload when a ConfigMap it mounts changes.**
  The Loki Deployment mounts `loki-homelab-config` and `loki-homelab-rules`. The Alloy
  DaemonSet mounts `loki-homelab-config` only, so a config edit rolls both and a rules edit
  rolls Loki alone.

- Alloy replaced Promtail on 2026-09-02 (Promtail reached end of life 2026-03-02).

- **The `job` label values are not this role's to choose.** They render from `loki_streams` in
  `estate/vars.yml`, shared with the Pi's Alloy and with every selector that reads them
  (#3740). `tests/services/scraping/test_loki_stream_labels.py` fails when an emitted value
  and the consumers' values drift apart.

- **`stage.replace` stages redact credentials on the way in.** Each substitutes the
  capture group only, so the rest of the record survives:
  - Home Assistant's cast `refresh_token`, which a failed cast logs (issue #3015) unless HA's
    own `logger.filters` drops the record first, so this stage is the backstop.
  - Prowlarr's `apikey=` in the *arr Torznab error URLs (#6276).
  - The token half of any Discord webhook URL, which Flux's notification-controller logs when
    a post fails. This stage is unscoped, because other workloads hold Discord webhook URLs
    too.
  - Home Assistant's `/api/webhook/<id>` in Traefik's access lines. A mobile_app
    registration's id authenticates the companion app.
  - PeaNUT's `AUTH_SECRET`. PeaNUT prints it at every start, whether it generated the secret
    or read it from the environment, so setting the env var does not stop the line.
  - Credential-bearing query parameters in the `access-log-rotate` container's Traefik lines:
    `api_key` and `apikey` in any letter case, `access_token`, `token` and `code`, plus the
    Subsonic `u`, `t`, `s` and `p` under `/rest/` only, because `p=` is pagination elsewhere.
    The parameter name stays, so a count by name still works.

  `tests/k8s/alloy/_alloy_pods_pipeline.py` runs the rendered stages over a line, scoped as
  Alloy scopes them, and the `test_alloy_redacts_*` files under `tests/k8s/` fail on
  either half. `scripts/diagnostics/probe_lib/core.py:redact_log_secrets` carries the same
  patterns for output.
  `tests/k8s/alloy/test_alloy_redacts_access_log_query_credentials.py` also fails when the
  access-log stages and `redact_log_secrets` redact different names. Each stage is prospective: a record shipped before it still carries
  the value for the 744h retention window, and `kubectl logs` still shows it, because Alloy
  reads the pod's log file and never rewrites it.

- **Pod lines carry a `level` structured-metadata field, never a label.** The last stages of
  `loki.process "pods"` read the line's own level token in logfmt, logrus, JSON, loguru, ANSI,
  bracketed, timestamp-prefixed and klog shapes. They file it as `debug`, `info`, `warn`,
  `error` or `fatal`, so `{namespace="homelab"} | level="error"` filters every format at once.
  A line with no token carries no field. Loki's own `detected_level` guesses from bare words,
  and filed a `[WRN] ... error receiving data` line as an error.
  `tests/k8s/alloy/test_alloy_tags_pod_log_level.py` runs the rendered stages over real line shapes.

- **The access-log drop keeps a person's 302 and drops a pod's.** blackbox-exporter's
  `http_sso_302` module probes every SSO-gated name from the pod CIDR, and those probes were
  about 35,000 of 37,000 302s a day. The drop counts as `traefik_pod_probe_302` in
  `loki_process_dropped_lines_total`. `tests/services/traefik/test_traefik_access_log_drop.py` holds
  both halves.

- **The Flux controllers' and the CrowdSec LAPI's routine info lines are dropped here**
  (#8988), because a level flag on either app would also hide lines worth keeping. Flux at
  `--log-level=error` loses its warnings. CrowdSec logs a ban and a `WAF block:` at info, so a
  global warn level hides them. Each drop names one success shape; Flux's applies that changed
  an object, its dispatched failure events and CrowdSec's non-2xx LAPI calls still ship.
  `tests/k8s/alloy/test_alloy_drops_routine_success_lines.py` holds each shape both ways, through
  `dropped_by` in `tests/k8s/alloy/_alloy_pods_pipeline.py`. blackbox-exporter, exportarr and
  karakeep run at warn in their own config instead. The Pi's Alloy drops docker-proxy's 2xx
  request lines and keeps its 403s and 503s
  (`hosts/lib/tests/pi_compose/test_pi_compose_alloy.py::test_a_proxy_denial_or_dead_socket_line_still_ships`).

- **Host lines carry a `program` label, and the line itself is untouched.** The
  `loki.process "host"` stage extracts the rsyslog tag from syslog and authlog lines (#6163).
  `HostLogErrors` counts syslog's fatal-pattern lines per machine and program over 6h, and
  `HostOutOfMemoryKill` pages on the first host-wide OOM kill, on daniel-pi too through its
  journal.log arm.
  `HostFilesystemRemountedReadOnly` pages on the first ext4 read-only remount, over a 1h range
  that outlasts the weekly reboot's mute. It catches a remount that clears while the node
  hosting Prometheus boots, before any scrape. A remount that persists is
  `KubeletCSIMountReadOnly`'s, since this rule stores nothing when loki-homelab's own claim is
  the read-only one. The stage runs
  only `stage.regex` and `stage.labels`, because those rules' line filters and the `event=`
  logfmt queries read the raw rsyslog line. `tests/k8s/alloy/test_alloy_labels_host_program.py` fails on a missing
  label or an added stage. A `uv run` cron logs under the tag `uv`, so the line names the script.

- **k3s's own log ships warnings and worse only, as `{job="k3s"}` on each node** (#6177).
  `/var/log/k3s.log` is kept out of the journal and syslog on purpose, and Alloy tails the file
  directly. The `loki.process "k3s"` stage drops every line without a warn, error or fatal
  level, and it drops kube-router's per-sync IPv6 ipBlock warning by name. That warning was
  95% of the remaining volume. An empty stream on a quiet day is the filter working, so nothing
  watches this stream for freshness. No rule reads it: kubelet's `Failed to start node shutdown
  manager` line is the diagnosis a reader looks up, and the alert reads the lock itself
  (`hosts/components/k3s-server/files/kubelet-shutdown-lock-check.sh`), because kubelet logs
  nothing on success. `tests/k8s/alloy/test_alloy_ships_k3s_log.py` runs the
  filter over real line shapes and holds the path to the `k3s_log_file` both k3s host components
  carry.
  **A selector is a double-quoted LogQL string, never a backtick one.** Alloy's match-stage
  parser rejects a backtick string that Loki accepts, and that crash-looped the DaemonSet on
  2026-10-29. The `validate-alert-rules` hook boots the pinned Alloy on the rendered config
  (`scripts/validate/alert_rules.py:run_alloy_load`), because `alloy validate` never builds
  the stages and so accepts the bad selector.

- **auditd's log ships as `{job="audit"}` on each node** (server#8250). It carries the
  records of the Claude Code guardrail watches that `claude-guardrail-audit` loads, under the
  keys `claude-guardrail` and `claude-memory`. The `loki.process "host_audit"` stage drops the
  kernel's BPF, netfilter and systemd-service records and their unkeyed SYSCALL lines, which
  were about 15000 of 27000 lines in 10 hours on daniel-box. One event spans several lines that
  share `msg=audit(<time>:<serial>)`, so find the key on the SYSCALL line, then read the PATH
  line with the same serial. `tests/k8s/alloy/test_alloy_ships_audit_log.py` runs the drops
  over real line shapes.

## Ruler

Loki's ruler evaluates the LogQL rules in `k8s/roles/loki-homelab/files/rules/` and sends each
firing alert to Alertmanager in the observability namespace, on its Service at port 9093
(`k8s/roles/loki-homelab/templates/configmap.yaml.j2`).

- **The tenant directory is a ConfigMap mount.** `templates/rules-configmap.yaml.j2` renders
  the `loki-homelab-rules` ConfigMap, one key per group in `loki_homelab_rule_groups`
  (`k8s/roles/loki-homelab/defaults/main.yml:loki_homelab_rule_groups`). The
  Deployment mounts it at `/etc/loki-rules/fake`, because `fake` is the tenant Loki uses when
  `auth_enabled` is false. The ruler's scratch copy, `rule_path`, sits on the claim.
- **A new rule file joins the list in the same commit.** The template names each file rather
  than globbing, so a file the list omits never reaches the ruler. The `validate-alert-rules`
  hook fails when the files, the list and the rendered keys disagree
  (`scripts/validate/tests/alerts/test_validate_alert_rules.py::test_a_loki_rule_file_the_list_does_not_name_is_flagged`),
  and it parses every expression with `lokitool`
  (`scripts/validate/tests/alerts/test_validate_alert_rules.py::test_a_lokitool_rejection_of_a_loki_rule_file_is_flagged`).
- **The group interval sets the query load.** `homelab-logs` evaluates every 5m
  (`k8s/roles/loki-homelab/files/rules/homelab-logs.yaml`), the
  monitor-bridge `INTERVAL`, rather than Loki's 1m default. Each evaluation is a range query
  on this Loki.
- **Every rules edit restarts Loki.** The Loki Deployment mounts the rules ConfigMap
  (`k8s/roles/loki-homelab/templates/deployment.yaml.j2`), so the
  renderer's restart checksum moves and the `Recreate` pod rolls, which restarts the ruler.
  Alloy does not mount it and does not roll. When a config edit rolls Alloy, it resumes from
  its positions file, so a restart costs an ingestion pause, not lost lines.
- **The ruler's alerts never reach Prometheus.** It writes `ALERTS` only to a remote-write
  target, and Prometheus runs without a remote-write receiver. So `probe.py health
  loki-homelab` cannot see a log rule's alert; read the ruler's own `loki_prometheus_*`
  metrics instead.

## A departed pod's logs survive it — an empty result is usually the query

Loki keeps what a pod wrote after the pod is deleted, rescheduled or lost to a node reboot,
once Alloy has opened the pod's log file. The two exceptions are at the end of this section.

**HISTORY —** Measured 2026-09-10 over a 2-day window on `{namespace="homelab"}`: dozens of ReplicaSet
generations that no longer exist still answer — `artifacts-7989779d8b-29kwl`,
`authelia-558c86567-fv9cr`, eight `homepage-*` pods — several with lines continuing past their
successor's first line. `speedtest-685455d6d9-fb847`, the pod #1604 reported as holding
nothing, answers with its `Pinged hostname` line stamped `2026-09-09 11:00:04`.

So an empty result for a pod that went away is a claim about the query, not about the pod,
until you have ruled out the query's window and its line budget, and the pod lived longer
than about 5 seconds. `probe.py loki-query --help`
(`scripts/diagnostics/probe_lib/cli_parser.py:_build_parser`) gives each default under
`--since` and `--limit`, and says how each one returns nothing for a
pod that did log.

Two cases are genuinely not durable, and both are narrower than "the pod's logs":

- **A pod deleted within about 5 seconds of starting leaves nothing.** Alloy's
  `discovery.kubernetes` publishes targets at most once every 5 seconds, a constant no config
  attribute changes, and `local.file_match` re-globs every 10. Kubelet removes the pod's log
  file when the pod is deleted. A file that appears and disappears between two publishes is
  never opened. A file Alloy has opened is read to its end, so the loss is the whole pod or
  nothing. A Job's or CronJob's pod is kept after it completes, so it is not at risk, but a
  pod its controller deletes on exit is. Airflow's task pods were the measured case, and
  `k8s/roles/airflow/templates/pod-template.yaml.j2` makes each one linger past both
  intervals.
- **A line written just before a node goes down.** The container can write a line in the
  seconds between Alloy's last read and the node going down. Nothing here bounds that window,
  and no measurement in this repo has sized it.
