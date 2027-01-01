# Log Filtering and Redaction

Alloy ships the homelab's logs to Loki, and its `loki.process` stages drop, label and redact lines on
the way. This page lists what each stage in `k8s/roles/loki-homelab/` does and which test holds it.
`k8s/roles/loki-homelab/CLAUDE.md` holds the rules for editing the role, and each pod's
log-retention measurement.

## Redaction stages

Each `stage.replace` substitutes the capture group only, so the rest of the line survives. The stages
redact:

- Any `refresh_token` in Home Assistant's lines.
- Prowlarr's `apikey=` in the *arr indexer error URLs.
- The token half of any Discord webhook URL, which Flux's notification-controller logs when a post
  fails. This stage is unscoped, because other workloads hold Discord webhook URLs too.
- Home Assistant's `/api/webhook/<id>` in Traefik's access lines. A `mobile_app` registration's id
  authenticates the companion app.
- Credentials in query parameters in the `access-log-rotate` container's Traefik lines: `api_key` and
  `apikey` in any letter case, `access_token`, `token`, `code`, `jwt` and `authSig`. The parameter
  name stays, so a count by name still works.
- The whole query of a `/rest/` or `/share/img/` request in the same lines.
- The whole query of each `https://` address in Authelia's lines.

The `access-log-rotate` sidecar replaces the same values before it prints a line
(`k8s/roles/traefik/templates/config/access-log-rotate.j2`), so `kubectl logs` does not show them
either. `tests/k8s/alloy/test_alloy_redacts_access_log_query_credentials.py` fails when the sidecar
and the stages replace a value differently.

`tests/k8s/alloy/_alloy_pods_pipeline.py` runs the rendered stages over a line, scoped as Alloy
scopes them, and the `test_alloy_redacts_*` files under `tests/k8s/` check both what is redacted and
what survives. `scripts/diagnostics/probe_lib/core.py:redact_log_secrets` carries the same patterns
for probe output. `tests/k8s/alloy/test_alloy_redacts_access_log_query_credentials.py` also fails
when the access-log stages and `redact_log_secrets` redact different names or paths.

## The `level` structured-metadata field

The last stages of `loki.process "pods"` read the line's own level token in logfmt, logrus, JSON,
`loguru`, ANSI, bracketed, timestamp-prefixed and klog shapes. They file it as `debug`, `info`,
`warn`, `error` or `fatal`, so `{namespace="homelab"} | level="error"` filters every format at once.
A line with no token carries no field. Do not use Loki's own `detected_level`, which guesses from
bare words. `tests/k8s/alloy/test_alloy_tags_pod_log_level.py` runs the rendered stages over real
line shapes.

## Access-log drop

The stages drop Traefik's fast 200, 204 and 304 lines. Requests to Authelia's `/api/firstfactor`,
`/api/secondfactor` and `/api/oidc/consent` endpoints are the exception and always ship, so a
completed login or a given consent is on record.

The stages also drop blackbox-exporter's `http_sso_302` probes of every SSO-gated name, which come from
the pod CIDR and are most of the 302s in a day. The drop counts as `traefik_pod_probe_302` in
`loki_process_dropped_lines_total`. `tests/services/traefik/test_traefik_access_log_drop.py` holds
both halves. `traefik_pod_probe_401` takes the two probes whose healthy answer is a 401, and
`authelia_pod_probe` takes Authelia's own record of the SSO probes. That one takes the bare front page
of a `.local.` name only, so a deeper path and a public name still ship.

## Health checks, saves and idle polls

- `health_check_ok` takes a health check that one of nine named apps answered with 200. A new app's
  checks ship until its container joins the selector.
- `mqtt_kubelet_probe` takes the kubelet's probe connections to the MQTT broker, and
  `redis_routine_save` takes redis's save messages.
- A failed check, a LAN client of the broker and redis's own warnings still ship.
- `tempo_no_jobs` takes the error Tempo logs when its scheduler has no work.
- `zot_gc_absent_platform` takes zot's garbage-collection warning about a platform no node pulled.

`tests/k8s/alloy/test_alloy_drops_routine_success_lines.py` holds each shape both ways. Karma and
Meilisearch run at warn and Tempo at error.

## Routine info lines of Flux and CrowdSec

The stages drop the routine info lines of the Flux controllers and the CrowdSec API. A level flag on
either app would also hide lines worth keeping: Flux at `--log-level=error` loses its warnings, and
CrowdSec logs a ban and a `WAF block:` at info. Each drop names one success shape. Flux's applies that
changed an object, its dispatched failure events and CrowdSec's non-2xx API calls still ship.
`tests/k8s/alloy/test_alloy_drops_routine_success_lines.py` holds each shape both ways, through
`dropped_by` in `tests/k8s/alloy/_alloy_pods_pipeline.py`. blackbox-exporter, exportarr and karakeep
run at warn in their own config instead.

## Routine reads of zot

zot writes one info `HTTP API` line for each request, and kubelet probes and image pulls make most of
them GETs. The `zot_routine_read` drop takes the info lines of a GET or HEAD that zot answered 2xx.
The tagger's PUT and DELETE lines, a refused or missing read, the garbage-collection lines, warnings
and errors still ship, so a removal is still checked in Loki. zot also writes an info line for each
password login, and the `zot_writer_login` drop takes the tagger's. `kubectl logs` holds every line
until the kubelet rotates it. The same test holds each shape.

## Loki's refused deletion lookup

Both Loki stores set `deletion_mode: disabled`. Each query then asks the compactor for delete
requests, which refuses, and Loki logs that at warn and at error for each query part. The
`loki_delete_disabled` drop takes a line whose whole `err` field is that refusal, so every other
error of Loki's ships. The same test holds it both ways.

## Host lines and the `program` label

The `loki.process "host"` stage extracts the rsyslog tag from syslog and `auth.log` lines. These rules
read them:

| Alert | What fires it |
|---|---|
| `HostLogErrors` | syslog's fatal-pattern lines, counted per machine and program over 6h, without the kernel's kills at a cgroup's own memory limit |
| `HostOutOfMemoryKill` | the first host-wide out-of-memory kill, on daniel-pi0 too through its journal.log arm |
| `HostFilesystemRemountedReadOnly` | the first ext4 error or read-only remount, over a 1h range that outlasts the weekly reboot's mute; a remount during an unmount does not count |

`HostFilesystemRemountedReadOnly` catches a remount that clears while the node hosting Prometheus
boots, before any scrape. A remount that persists is `KubeletCSIMountReadOnly`'s, because this rule
stores nothing when the `loki-homelab` claim is the read-only one.

A `uv run` cron logs under the tag `uv`, so read the line to find the script. `{program="claude"}`
holds Remote Control's session events but not its once-a-second status redraw. The unit's
`drop-redraw` filter drops the redraw before journald stores it, so neither `/var/log/syslog` nor
Alloy reads it (`docs/hosts/host-baseline-record.md`).

## Longhorn's log lines that page

`LonghornReplicasDisagree` and `LonghornVolumeDetachedWhileUnmounting` each read a line that
longhorn-manager writes once, with no metric behind it. Both capture a name from the line with
`regexp` and group by it, so one message lists every volume or pod.
`tests/services/alert_rules/test_longhorn_log_rules.py` runs both rules over Longhorn's line shapes.
**A Longhorn upgrade can reword a line, and then its rule goes silent without an error.**

## k3s's own log

k3s's own log ships warnings and worse only, as `{job="k3s"}` on each node. `/var/log/k3s.log` stays
out of the journal and syslog on purpose, and Alloy tails the file directly. The `loki.process "k3s"`
stage drops every line without a warn, error or fatal level. An empty stream on a quiet day is the filter working, so nothing watches
this stream for freshness. No rule reads it. kubelet's `Failed to start node shutdown manager` line
is the diagnosis to look up, and the alert reads the lock itself
(`hosts/components/k3s-node/templates/kubelet-shutdown-lock-check.sh.j2`), because kubelet logs
nothing on success. `tests/k8s/alloy/test_alloy_ships_k3s_log.py` runs the filter over real line
shapes and holds the path to the `k3s_log_file` in `hosts/components/k3s-node/defaults/main.yml`.

## The API server's audit log

The audit log ships as `{job="k8s-audit"}` from daniel-box. The `loki.process "k8s_audit"` stage
drops one kind of line: a patch by Flux's kustomize-controller whose first query parameter is
`dryRun=All`, which changes nothing. Its real patches and every other account's requests ship, and
the apiserver's own file on daniel-box keeps every request for about a day. The drop counts as
`flux_dry_run_audit` in `loki_process_dropped_lines_total`.
`tests/k8s/alloy/test_alloy_drops_routine_success_lines.py` holds it both ways.

## auditd's log

auditd's log ships as `{job="audit"}` on each node. It carries the records of the Claude Code
guardrail watches that `claude-guardrail-audit` loads, under the keys `claude-guardrail` and
`claude-memory`, and of the account, ssh and sudo watches that the `host-hardening` component ships,
under `identity`, `sshd` and `actions`. `HostAccessRulesChanged` reads the last two. The `loki.process "host_audit"` stage drops the kernel's BPF, netfilter and
systemd-service records and their SYSCALL lines that carry no key. One event spans several lines that
share `msg=audit(<time>:<serial>)`, so find the key on the SYSCALL line, then read the PATH line with
the same serial. `tests/k8s/alloy/test_alloy_ships_audit_log.py` runs the drops over real line shapes.
daniel-pi0's forwarder pushes its ssh sign-ins to the same job and no other audit record
(`hosts/components/pi-log-forwarder/homelab-log-forwarder.conf.j2`).
