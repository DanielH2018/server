# The `loki-homelab` pipeline catalogue

This page lists what each Alloy `loki.process` stage in `k8s/roles/loki-homelab/` drops, labels
or redacts, with the measurements behind each stage. `k8s/roles/loki-homelab/CLAUDE.md` keeps
the rules a session follows when it edits the role. A pod's log-retention measurement is in
that file too, under its own heading.

Alloy replaced Promtail on 2026-09-02 (Promtail reached end of life 2026-03-02).

## Redaction stages

Each `stage.replace` substitutes the capture group only, so the rest of the record survives.

- Any `refresh_token` in Home Assistant's lines. The Google Cast integration, deleted on
  2026-12-23, logged one when a cast failed (issue #3015).
- Prowlarr's `apikey=` in the *arr indexer error URLs (#6276).
- The token half of any Discord webhook URL, which Flux's notification-controller logs when
  a post fails. This stage is unscoped, because other workloads hold Discord webhook URLs
  too.
- Home Assistant's `/api/webhook/<id>` in Traefik's access lines. A `mobile_app`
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
access-log stages and `redact_log_secrets` redact different names.

## The `level` structured-metadata field

The last stages of
`loki.process "pods"` read the line's own level token in logfmt, logrus, JSON, `loguru`, ANSI,
bracketed, timestamp-prefixed and klog shapes. They file it as `debug`, `info`, `warn`,
`error` or `fatal`, so `{namespace="homelab"} | level="error"` filters every format at once.
A line with no token carries no field. Loki's own `detected_level` guesses from bare words,
and filed a `[WRN] ... error receiving data` line as an error.
`tests/k8s/alloy/test_alloy_tags_pod_log_level.py` runs the rendered stages over real line shapes.

## Access-log drop

blackbox-exporter's
`http_sso_302` module probes every SSO-gated name from the pod CIDR, and those probes were
about 35,000 of 37,000 302s a day. The drop counts as `traefik_pod_probe_302` in
`loki_process_dropped_lines_total`. `tests/services/traefik/test_traefik_access_log_drop.py` holds
both halves.

## Routine info lines of Flux and CrowdSec

The Flux controllers' and the CrowdSec LAPI's routine info lines are dropped here
(#8988), because a level flag on either app would also hide lines worth keeping. Flux at
`--log-level=error` loses its warnings. CrowdSec logs a ban and a `WAF block:` at info, so a
global warn level hides them. Each drop names one success shape; Flux's applies that changed
an object, its dispatched failure events and CrowdSec's non-2xx LAPI calls still ship.
`tests/k8s/alloy/test_alloy_drops_routine_success_lines.py` holds each shape both ways, through
`dropped_by` in `tests/k8s/alloy/_alloy_pods_pipeline.py`. blackbox-exporter, exportarr and
karakeep run at warn in their own config instead.

## Host lines and the `program` label

The
`loki.process "host"` stage extracts the rsyslog tag from syslog and `auth.log` lines (#6163).
`HostLogErrors` counts syslog's fatal-pattern lines per machine and program over 6h, and
`HostOutOfMemoryKill` pages on the first host-wide OOM kill, on daniel-pi too through its
journal.log arm.
`HostFilesystemRemountedReadOnly` pages on the first ext4 read-only remount, over a 1h range
that outlasts the mute during the weekly reboot. It catches a remount that clears while the node
hosting Prometheus boots, before any scrape. A remount that persists is
`KubeletCSIMountReadOnly`'s, since this rule stores nothing when the `loki-homelab` claim is
the read-only one. A `uv run` cron logs under the tag `uv`, so the line names the script.
`{program="claude"}` holds Remote Control's session events but not its once-a-second status
redraw. The unit's `drop-redraw` filter drops the redraw before journald stores it, so neither
`/var/log/syslog` nor Alloy ever reads it (`docs/hosts/host-baseline-record.md`).

## Longhorn's log lines that page

`LonghornReplicasDisagree` and `LonghornVolumeDetachedWhileUnmounting` each read a line that
longhorn-manager writes once, with no metric behind it. Both capture a name from the line with
`regexp` and group by it, so one message lists every volume or pod.
`tests/services/alert_rules/test_longhorn_log_rules.py` runs both rules over Longhorn's line
shapes. A Longhorn upgrade can reword a line, and then its rule goes silent without an error.

## k3s's own log

k3s's own log ships warnings and worse only, as `{job="k3s"}` on each node (#6177).
`/var/log/k3s.log` is kept out of the journal and syslog on purpose, and Alloy tails the file
directly. The `loki.process "k3s"` stage drops every line without a warn, error or fatal
level, and it drops kube-router's per-sync IPv6 ipBlock warning by name. That warning was
95% of the remaining volume. An empty stream on a quiet day is the filter working, so nothing
watches this stream for freshness. No rule reads it: kubelet's `Failed to start node shutdown
manager` line is the diagnosis a reader looks up, and the alert reads the lock itself
(`hosts/components/k3s-server/templates/kubelet-shutdown-lock-check.sh.j2`), because kubelet logs
nothing on success. `tests/k8s/alloy/test_alloy_ships_k3s_log.py` runs the
filter over real line shapes and holds the path to the `k3s_log_file` both k3s host components
carry.

## auditd's log

auditd's log ships as `{job="audit"}` on each node (server#8250). It carries the
records of the Claude Code guardrail watches that `claude-guardrail-audit` loads, under the
keys `claude-guardrail` and `claude-memory`. The `loki.process "host_audit"` stage drops the
kernel's BPF, netfilter and systemd-service records and their SYSCALL lines that carry no key, which
were about 15000 of 27000 lines in 10 hours on daniel-box. One event spans several lines that
share `msg=audit(<time>:<serial>)`, so find the key on the SYSCALL line, then read the PATH
line with the same serial. `tests/k8s/alloy/test_alloy_ships_audit_log.py` runs the drops
over real line shapes.
