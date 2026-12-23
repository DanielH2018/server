# scrutiny — SMART disk monitoring

Scrutiny's web UI plus a collector DaemonSet and an InfluxDB backend that holds the
SMART trend history (`k8s/roles/scrutiny/builder.py:web`,
`k8s/roles/scrutiny/builder.py:collector`,
`k8s/roles/scrutiny/builder.py:influxdb`). See repo-root `CLAUDE.md` for shared conventions.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=scrutiny` gates the rollout
- **Images:** `ghcr.io/analogj/scrutiny` (`scrutiny_k8s_web_image`), `ghcr.io/analogj/scrutiny`
  (`scrutiny_k8s_collector_image`), `influxdb` (`scrutiny_k8s_influxdb_image`)
- **Route:** `scrutiny.<domain>` · `scrutiny.local.<domain>`, Authelia one_factor
- **Claims:** `scrutiny-influxdb-data` (no backup (listed in k3s_longhorn_nobackup_volumes)),
  `scrutiny-web-config` (weekly -> B2 (default target))
<!-- /generated_from -->

- **The Authelia bypass is GET/HEAD only**, on three paths — `/api/summary`, `/api/health`, `/api/device/<wwn>/details` — from the LAN
  and the pod CIDR, configured in the authelia role, not here. It exists for `probe.py
  scrutiny` and the `blackbox-extra` job's probe of `/api/health`, the only two callers that cross the
  route. Every writer addresses the ClusterIP `http://scrutiny:8080` instead and never
  meets Authelia: the collector DaemonSet (`COLLECTOR_API_ENDPOINT`), monitor-bridge
  (`SCRUTINY_URL`) and homelab-mcp. Scrutiny's web app has no auth of its own, so a wider
  bypass would hand the LAN `DELETE /api/device/:uuid` and `POST /api/settings`.
- **`scrutiny-influxdb-data`** (2Gi) is deliberately not backed up. It holds only the SMART
  time series, which the daily collector runs rebuild; the reason sits beside the
  `no_backup_claims` key of this role's `containers_list` entry in
  `k8s/services.yml`, which `k3s_longhorn_nobackup_volumes` derives
  from.
  **`scrutiny-web-config`** (1Gi) is the SQLite config DB: device metadata and notification
  settings. Both claims are `k8s_claims` entries in `defaults/main.yml`.
- **The rolling branch tags** are `master-web` and `master-collector`.
- **Renovate does not automerge its image bumps** (`k8s_autodeploy: false`). The images ride
  rolling branch tags on a stateful monitor, and the InfluxDB and web Deployments are
  `Recreate` with RWO claims, so a bump that rolls either takes the UI and API down briefly.
- Flux applies this tag only after the authelia and traefik Kustomizations are Ready.
- **Its rollout.** The Kustomization's `wait` holds the web Deployment's rollout, and the
  renderer stamps the restart checksum on `scrutiny-web`. The builder's `NO_RESTART` names the
  other two workloads, so neither InfluxDB nor the collector carries the checksum, and
  neither rolls on a config or Secret change. The builder lists `service.yaml` in
  `OMITTED_DEFAULTS`, because its two Services sit in `influxdb.yaml` and `web.yaml`.
- **The credentials Secret substitutes from `homelab-cluster-vars`.**
  `scrutiny_influxdb_admin_password` and `scrutiny_influxdb_token` are `${<key>}`
  placeholders in the published render. Flux substitutes the values from the
  `homelab-cluster-vars` Secret, which it decrypts from `secrets/cluster-vars.sops.env`.
  The Kustomization depends on `cluster-vars`, so a rotated value is live before scrutiny
  reconciles. A rotation reaches the cluster only through `cluster_vars.py write`. Only
  the operator runs it, after a rotation; the new value and the cluster file land in one commit. The
  rotation rolls `scrutiny-web` through its checksum. It does not roll InfluxDB, which reads
  its credentials only at first-run setup.

## Notable

- **The InfluxDB fence (`k8s/roles/scrutiny/builder.py:influxdb_fence`) ships in THIS role, not in netpol-baseline**.
  scrutiny-web EXITS rather than degrades when InfluxDB is unreachable: it calls
  `/api/v2/setup` during AppEngine.Setup and `panic(err)`s on a connection error instead of
  retrying (upstream `webapp/backend/pkg/web/middleware/repository.go`, read against upstream
  master). `wait-for-influxdb` in `k8s/roles/scrutiny/builder.py:web` holds the web container for up to
  60 x 2s until InfluxDB answers, so with the policy absent the pod fails init after two
  minutes. Without that init container a shared restart costs a crash and a `restarts=1` that
  fails `probe.py health scrutiny`'s 180s window. A probe cannot cover this, because the panic
  happens before either probe runs. Same class as authelia's session store.
  `tests/services/apps/test_scrutiny_influxdb_policy.py` pins the co-location, the
  port and the file's place in the role's render. The policy carries no `netpol_baseline_enforced` branch:
  that lever is a netpol-baseline role default and role defaults are role-scoped, so it does not
  resolve here.
- The images are pinned by digest on a **rolling tag**, matching the retired Docker
  copy's policy: Renovate can raise a digest PR for a new commit on the same tag, but
  cannot move the tag itself. A tag move stays a deliberate, supervised change: its PR is
  reviewed and merged by hand, and `promote` applies it.
- The collector runs on its own cron (`scrutiny_k8s_collector_cron`, daily at
  midnight UTC), pinned because monitor-bridge's SMART-freshness check has a fixed window
  and must not depend on the image's own default schedule. The container's `TZ` is `UTC`, not
  the homelab's timezone, so that two consecutive readings span one UTC day. The "Disk data
  written per day" panel on the Homelab history board subtracts them.
- **A rollout that moves the collector's run time can skip a day's reading.** When the new
  time has already passed that UTC day and the old one has not yet come, no run happens until
  the next day. SMART freshness then pages after 26 hours, and the warehouse never gets that
  day's row. To avoid the gap, land the change after the old run time and before the next new
  one. If it landed inside the gap, the operator runs
  `/opt/scrutiny/bin/scrutiny-collector-metrics run` once in each `scrutiny-collector` pod
  before the UTC day ends.
  `COLLECTOR_RUN_STARTUP` is not the fix: it takes a reading at every restart, and the
  day's last reading is the one the warehouse keeps.
- **InfluxDB and the web run on a read-only root**, each with a `/tmp` emptyDir. InfluxDB's
  first-run setup writes `/tmp/config.json`, and the web's SQLite keeps its temp files there.
  Every other write lands on a claim or the `/etc/influxdb2` emptyDir.
- **Scrutiny sends no notification of its own; monitor-bridge is the single pager.**
  `check_scrutiny` reads `/api/summary` on a poll of at most 300 s and pages on a non-zero
  `device_status`, which is the same SMART self-assessment and the same Scrutiny attribute
  thresholds scrutiny's own alert fired on. It also covers freshness, wear and temperature,
  it exports an up/down verdict, and it pages when the collector stops reporting at all.
  The shoutrrr `SCRUTINY_NOTIFY_URLS` path is off because it would be a
  second page for one failed disk, and it adds no threshold the bridge lacks.
- **Do not re-add a notify path here without moving `check_scrutiny` out of the way first.**
  Two senders on one threshold page twice for one disk. Two upstream traps make re-adding
  it look easier than it is: the env key is top-level `notify.urls`, so
  `SCRUTINY_WEB_NOTIFY_URLS` (the shape the neighbouring `SCRUTINY_WEB_INFLUXDB_*` keys
  suggest) boots clean and notifies nothing; and `notify.level` is deprecated upstream and
  rejected at startup with a `ConfigValidationError`, so `SCRUTINY_NOTIFY_LEVEL` crashloops
  the pod. The level is dashboard state — SQLite in `scrutiny-web-config`, not the repo —
  so nothing in this role can hold it either way.
