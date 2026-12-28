# node-exporter — Prometheus host metrics, daniel-box and daniel-server

Prometheus `node_exporter` as a DaemonSet
(`k8s/roles/node-exporter/builder.py:daemonset`).

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=node-exporter` gates the rollout
- **Image:** `prom/node-exporter` (`node_exporter_k8s_image`)
- **Route:** none (its builder writes no `ingressroute.yaml`)
- **Claims:** none (no PVC)
<!-- /generated_from -->

- **Runs on:** daniel-box and daniel-server (DaemonSet, no `nodeSelector`). daniel-pi5's taint
  keeps the DaemonSet off, and that host runs its own exporter from its package
  (`hosts/components/pi-node-exporter/`).
- **`hostNetwork: true`, `hostPID: true`** — required so `node_*` describes the node
  (interfaces, `/proc`) rather than a pod netns; the standard node-exporter posture.
- **Mounts:** `/proc`, `/sys`, `/` (as `/rootfs`), all **read-only** `hostPath` — no write
  access despite `hostNetwork`/`hostPID`.
- **Its own uid and gid.** All its containers run under the uid and gid that
  `k8s/roles/node-exporter/builder.py:UID` sets, which no other workload uses, because the pod
  has a view of the host's processes. The `host-view-pods-run-as-their-own-uid` row of
  `tests/k8s/rendered_properties/test_rendered_properties.py` holds every rendered pod with
  `hostPID`, or a hostPath of `/proc` or `/`, to a uid of its own.
- **Its rollout.** The Kustomization's `wait` reads the
  DaemonSet ready only when every scheduled pod is ready, so a node that goes NotReady
  mid-apply fails the wait. `k8s_autodeploy` gates no apply: Flux applies every merged change.
  It still decides whether Renovate automerges the image bump.
- **Renovate may automerge its image bump because** it is stateless with no PVC, a
  readinessProbe gates the rollout, and the image is version-pinned.

## Notable

- **CPU limit is 1 core, not the usual 200m**
  (`k8s/roles/node-exporter/builder.py:exporter`). node-exporter renders ~320 metric families per
  request, and under a tighter limit it was throttled on 42% of CFS periods.
- **The liveness probe execs busybox `wget` on `/metrics` every 60s, never an `httpGet`.**
  kubelet's HTTP prober reads a bounded prefix of the body and closes, and node_exporter then
  logs one `connection reset by peer` ERROR per unwritten family, about 280 per probe. `wget`
  reads the whole body. The probe stays on `/metrics` because only a render times out on a
  wedged collector (a dead NFS mount). Readiness hits `/` (200, no collector work) at the usual 10s, since
  it only proves the listener is up before the Kustomization's `wait` calls the DaemonSet ready.
  The `no-http-probe-on-a-metrics-route` row of
  `tests/k8s/rendered_properties/test_rendered_properties.py` refuses an `httpGet` there.
- **The `drm` collector is on for the GPU readings.** `--collector.drm` is off by default and
  reads amdgpu cards alone, so it reports `node_drm_*` on daniel-box and nothing for
  daniel-server's Intel card. The GPU row of the Hardware thermal board and the
  `gpu_busy_pct` rollup (`k8s/roles/airflow/files/dags/homelab_warehouse/prom_series.py`)
  read it. The GPU clock comes from the `hwmon` collector.
  `k8s/roles/node-exporter/tests/test_drm_collector.py` holds the flag.

## The textfile collector directory

The `node-exporter-textfile` hostPath, `/var/lib/node-exporter-textfile` on each node, is
mounted at `/textfile` and read by `--collector.textfile.directory`. A host producer drops a
`*.prom` file there, and Prometheus scrapes it with no change to this role.

- **Two kinds of producer.** A host job writes into the hostPath, and a sidecar of this DaemonSet
  writes into its own directory.
- **One host producer: `claude_cgroup.prom`.** The `claude-code` host component installs
  `hosts/components/claude-code/files/claude-cgroup-metrics.sh` and
  `homelab-claude-cgroup-metrics.timer`, which runs it as root every 30s on both nodes:
  daniel-box's and daniel-server's host packages both list the component. The script writes a `mktemp` file in the same directory,
  sets it to 0644 and moves it over `claude_cgroup.prom`, so the collector never reads a
  partial file.
- **Alertmanager pages on it.** The `ClaudeCgroup*` rules in
  `k8s/roles/observability/files/rules/hosts.yaml` read the series, and
  `ClaudeCgroupNotReporting` fires when an expected cgroup stops reporting while the scrape is
  up. It pairs each host with the cgroups that host must report, and expects `claude-rc` only on
  a host that runs the RC unit. A writer that stops on one node therefore pages while the other
  node still reports, and so does a file that is missing or malformed on one host.
  `tests/services/alert_rules/test_host_check_rule_literals.py::test_the_cgroup_pairs_follow_the_inventory`
  holds the pairs to the hosts whose package lists `claude-code` and to their RC toggle, and
  `tests/services/alert_rules/test_claude_cgroup_consumers_agree_with_the_writer.py` holds the
  rules' selectors to the series the writer emits.
- **The sidecar producer: `iscsi-sessions.prom`.** The `iscsi-sessions` container
  runs `k8s/roles/node-exporter/files/iscsi-sessions.sh`, which the builder inlines
  so that a script change rolls the DaemonSet. Every 60 s it reads
  `/sys/class/iscsi_session/*` and writes one `homelab_iscsi_session_info` series per
  session into the `node-exporter-iscsi-textfile` emptyDir. The exporter reads that
  directory through a second `--collector.textfile.directory`, a repeatable flag. A sidecar
  reaches both nodes through `promote`. observability's `IscsiSessionStale` pages on a session
  that is not `LOGGED_IN` for 15 minutes, and `IscsiSessionsNotReporting` pages on a file
  older than the script's `DEADLINE_S`.
  `k8s/roles/node-exporter/tests/test_iscsi_sessions.py::test_both_not_reporting_rules_carry_the_scripts_deadline`
  pins the rule literals to it. `docs/recovery/longhorn-disaster-recovery.md` has the cleanup.
- **The sidecar producer: `ghcr-mirror-pull`.** The container of that name
  runs `k8s/roles/node-exporter/files/ghcr-mirror-pull.sh`, inlined the same
  way. Every 600 s it GETs nut's manifest through the node's ghcr.io mirror endpoint with
  busybox's wget, and writes the verdict into the `node-exporter-ghcr-mirror-textfile`
  emptyDir. A second GET fetches the manifest by the digest the first returned, with one
  `Accept` line per type and the served type last, so a mirror that honours only the first
  line turns the check red. GNU wget sends only the last of several `Accept` headers, so the
  role's tests run busybox's wget, and CI's pytest-tools action installs it
  (`k8s/roles/node-exporter/tests/test_ghcr_mirror_pull.py::test_a_mirror_that_honours_only_the_first_accept_line_turns_the_check_red`).
  It lives here because this pod is hostNetwork, so the GET reaches zot's
  fence from the node grant containerd's pulls use, where a pod-network check is refused.
  `NODE_NAME`, from the downward API, picks the endpoint: zot's loopback hostPort on
  `k8s_zot_node`, and zot's pinned ClusterIP elsewhere. zot serves each upstream under a
  prefix, so the sidecar prepends `LOCAL_PREFIX` or `REMOTE_PREFIX`, the prefix
  `k8s/vars.yml:k8s_zot_upstreams` gives ghcr.io or docker.io. The tag comes from nut's
  `nut-ghcr-mirror-probe` ConfigMap, the one ConfigMap this pod names from another role's
  render. It is mounted as an optional directory, so a new tag arrives without a roll and a
  missing ConfigMap writes a down verdict. observability's `GhcrMirrorPullFailed` and
  `GhcrMirrorPullNotReporting` page on it.
- **The sidecar producer: `dockerhub-mirror-pull.prom`.** The `dockerhub-mirror-pull`
  container runs the same script against the node's docker.io mirror endpoint, zot under
  its docker.io prefix. It sets `CHECK`, `REPOSITORY` and `REFERENCE` in its
  environment, so it reads no ConfigMap: it GETs the exporter's own image,
  `node_exporter_k8s_image`, by digest. A digest GET is served from the mirror's store once
  cached, so the check spends none of Docker Hub's anonymous pull limit. It writes into the
  `node-exporter-dockerhub-mirror-textfile` emptyDir, a fourth textfile directory.
  observability's `DockerhubMirrorPullFailed` and `DockerhubMirrorPullNotReporting` page on it.
- **The producer metric contract governs every file here**
  (`docs/monitoring/alerting/alert-plane-rules.md`, *The producer metric
  contract*). A *check file* carries a verdict and follows the whole contract. A *gauge set*,
  such as `claude_cgroup.prom`, carries measurements only. It is exempt from the
  `homelab_check_*` series, because the check that reads it owns its absence, and it still
  follows the atomic write and the 0644 mode.
- **Every check file writes the `homelab_check_*` HELP text byte for byte as the others
  do.** node_exporter drops a family whose HELP differs from the one an earlier file gave it,
  and it sets `node_textfile_scrape_error`. A host producer calls
  `write_check_textfile`, which carries the lines. A sidecar has no library, so it copies them from
  `hosts/components/check-lib/files/homelab-check-lib.sh`, and
  `k8s/roles/node-exporter/tests/test_iscsi_sessions.py::test_every_check_file_producer_writes_the_same_help_text`
  compares them.

## Editing

`k8s/roles/node-exporter/builder.py` (`docs/deploy/homelab-render.md`, *A role's builder*).
The reason for each setting is a comment beside its field.
