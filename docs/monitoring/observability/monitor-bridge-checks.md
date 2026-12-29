# Monitor Bridge Checks

The `monitor-bridge` pod runs one check for each network or API source, every 5 minutes. It serves
each verdict as a `homelab_check_success` gauge, and a rule in observability pages when a gauge stays
down. This page says what each check watches, what turns it down, and the reason for its numbers.

`files/check_table.py`'s `CHECKS` is the authority on which checks exist. Each row names a
`verdicts/` function or check body that holds the exact rule. A test
(`test_fragments_bridge.py`) requires one bullet per row under *Live checks*, titled by the row's
`name`. If a bullet disagrees with the code, the code is right.
[How Monitor Bridge Works](monitor-bridge-internals.md) covers the gates, the exporters, the modules
and the operator prerequisites. `k8s/roles/monitor-bridge/CLAUDE.md` holds the rules for editing the
role.

To see each check's value, age and note, run `probe.py monitors --checks`.

## Live checks

The table is generated from `CHECKS` and lists every check and gate in registry order. The bullets
after it group the checks by domain. The bridge evaluates the two reachability gates first, and the
internals page lists which checks each gate suppresses.

--8<-- "assets/generated/fragments/bridge-checks.md"

- **`n8n`** watches each active n8n workflow through n8n's public API.
  - **Down when** a workflow fails `N8N_CONSECUTIVE_MAX` (3) times in a row, or when
    `N8N_SYSTEMIC_MAX` (2) or more workflows each fail `N8N_SYSTEMIC_STREAK` (2) or more times. The
    second rule pages an n8n-wide fault promptly and as one alert.
  - **The streak** accumulates across cycles, counted by execution id, because n8n does not save
    successful executions. A workflow's streak resets once its latest error ages past
    `N8N_FAIL_WINDOW`, and every streak resets on a bridge restart.
  - **Access:** `n8n:5678` over `apps` with the `X-N8N-API-KEY` header, bypassing Authelia. An empty
    `N8N_API_KEY` disables the check. An unreachable API, or a reply with no `data` list, is
    `down`.
- **`arr_queue`** watches the Sonarr and Radarr `/api/v3/queue`.
  - **Down when** an item has `trackedDownloadStatus == "warning"`, `trackedDownloadState ==
    "importBlocked"`, or `importPending` with `statusMessages`. The message names the release and app.
    A queue item that needs review pages on the cycle it is seen.
  - **To fix:** open the app's queue and review the release. A poisoned release can sit seeding with
    nothing else reporting it.
  - **An unreachable app** waits `ARR_FETCH_CONSECUTIVE` (3 cycles, 15 minutes), because each
    rollout of the app refuses connections for a while.
  - **Also down** on the first reply that has no `records` list or no `totalRecords`, or that holds
    fewer records than `totalRecords` (`bridge/common.py:full_records`).
  - **Sonarr's self-clearing title holds wait** `ARR_TITLE_HOLD_GRACE_H` (48). Sonarr applies "TBA
    title and recently aired" itself and releases it when the title arrives, or 48h after the episode
    aired. The wait applies only when every reason on the item is self-clearing, never to
    `importFailed` or an `error` status, and not to an item with no readable `added` time.
    autofix-bridge leaves such an item alone through the same `bridge/common.py:only_title_holds`.
  - **Keys:** an empty `SONARR_API_KEY` or `RADARR_API_KEY` skips that app, and both empty disables
    the check.
- **`prowlarr_indexers`** watches Prowlarr's `/api/v1/indexerstatus` and `/api/v1/indexer`.
  - **Down when** an indexer has failed for `PROWLARR_INDEXER_MIN_DOWN_MIN` (10080, one week),
    measured from Prowlarr's own `initialFailure`. Only a long outage pages, and the age survives a
    bridge redeploy. `ArrHealthFailing` pages when every indexer is down.
  - `PROWLARR_INDEXER_IGNORE` (`The Pirate Bay,1337x`) drops trackers whose backends flap for hours.
  - An empty `PROWLARR_API_KEY` disables the check. A null or unreadable `initialFailure` is skipped.
    An unreachable Prowlarr is `down`.
- **`maintainerr`** watches the Maintainerr pod's error lines in Loki.
  - **Down when** a `[ERROR]` or `[FATAL]` line appears later than `MAINTAINERR_STARTUP_GRACE_S`
    (600 s) after the container started, over the last `MAINTAINERR_WINDOW_H` (12 h) or since the
    grace ended, whichever is shorter. After a reboot the pod can start before Jellyfin and the *arrs
    answer, and only time tells those failed reads from real ones.
  - No running pod reads `up`, because the workload rules own that. A failed Prometheus or Loki read
    reads `up` with the error in its message, because `MaintainerrErrorsFound` has no `for:`.
  - The start time comes from `kube_pod_container_state_started`. The LogQL filter is a backtick raw
    string, because LogQL refuses `\[` in a double-quoted one.
- **`host_packages`** watches the host-package builder's two textfile series from daniel-box's node
  exporter.
  - **Down on the fetch arm** when `homelab_builder_fetch_timestamp_seconds` is absent or older than
    `BUILDER_MAX_FETCH_AGE_S` (1800 s): a dead timer, a missing token or a fetch that keeps failing.
  - **Down on the lag arm** when `homelab_builder_unbuilt_since_timestamp_seconds` is non-zero and
    older than `BUILDER_MAX_LAG_S` (7200 s), or absent. The builder then runs and exits 0 while no
    host receives a change, so no unit failure reports it.
  - **To fix:** the message names the `reason` and `sha`, and `docs/deploy/host-packages.md`, *The
    builder's pages*, has the fix for each reason.
  - A dead node exporter suppresses the row, so it pages once as `ScrapeTargetDown`.
- **`b2_reachable`** is the gate for the B2 checks. It calls `b2_authorize_account` (a Class C
  transaction) and then `b2_download_file_by_name` for a name that does not exist (Class B), because
  B2 caps the two classes separately, and separately from storage.
  - **Up** when the second call answers 404 `not_found`. Any other answer, such as 403
    `transaction_cap_exceeded`, is `down` with a `Class B probe:` prefix or B2's own error text.
    Check B2's caps first.
  - **It runs at most once per** `B2_PROBE_INTERVAL_S` (1800 s), and caches an answer B2 billed, so
    the probe does not spend the budget it watches. The first refusal after a good answer is probed
    again on the next cycle before it is cached.
  - **A failure that never reached B2** (DNS, connect, timeout) is retried after
    `B2_TRANSPORT_RETRY_S`, one cycle. `_get_json` re-raises `HTTPError` and wraps everything else in
    `RuntimeError`, so a test that fakes a cap denial must raise `HTTPError`
    (`_cap_denial()` in `test_check_b2_gate.py`).
  - **Limit:** it assumes B2 checks each class's cap before it looks up the name. If a breach leaves
    this check green, the probe needs a different call.
  - Empty credentials disable it.
- **`b2_storage`** sizes the B2 bucket the `B2_PROBE_*` key is scoped to
  (`files/checks/b2.py:check_b2_storage`).
  - **Down** past `B2_STORAGE_MAX_PCT` (80) of `B2_STORAGE_CAP_BYTES` (10 GB). It sums every file
    version, hidden ones included, because B2 bills them.
  - **Limit:** the sum leaves out unfinished large uploads, so it can read lower than the bill. B2
    bills their parts but lists each upload with a length of 0. The message names how many there
    are. Reading their bytes takes one `b2_list_parts` call per upload.
  - **Also down** when the listing hits `B2_STORAGE_MAX_PAGES` (50), since the total is then only a
    floor, when the key has no `bucketId`, and when a page has no `files` list or a
    listed version has no length.
  - **Caching:** each 1000 versions costs a Class C call. An `up` verdict holds for
    `B2_STORAGE_INTERVAL_S` (a day). A `down` one holds for `LOCK_DOWN_RETRY_S` (an hour) once the
    next cycle confirms it, so after you free space the row can stay down for an hour. The message
    ends in `(checked Nh ago)`. A failed listing is not cached.
  - Behind `b2_reachable`. Empty credentials disable it.
- **`b2_object_lock`** checks that bucket's Object Lock settings with two Class C calls
  (`files/checks/b2.py:check_b2_object_lock`).
  - **Down** when Object Lock is off or unreadable (the key lacks `readBucketRetentions`). Down when
    the bucket has a default retention, because Longhorn sends no Content-MD5 header and every weekly
    backup then fails. Down when the key Longhorn writes with holds `bypassGovernance`.
  - **`up` does not mean any object is locked.** The `b2-retention` host check on daniel-box reports
    whether the daily lock sweep ran.
  - Every answer from B2 is cached: `up` for `B2_LOCK_PROBE_INTERVAL_S` (a day), `down` for an hour
    once confirmed. Behind `b2_reachable`.
  - The record is [Locked Backup Buckets](../../adr/0041-b2-weekly-and-r2-etcd-snapshots-are-locked.md).
- **`r2_usage`** watches R2's free tier through Cloudflare's GraphQL Analytics API. Cloudflare offers
  no spending cap on R2, so this threshold is the only limit.
  - **Down** past `R2_USAGE_MAX_PCT` (80) of 10 GB stored, 1M Class A or 10M Class B operations in
    the month. It guards against a runaway client while the fix is still a config edit.
  - **Also down** past `R2_UPLOADS_MAX` (25) incomplete multipart uploads, which bill as storage and
    do not show in an object listing. A bucket lifecycle rule, set by hand, is the real fix.
  - **An answer with no storage number is not an empty bucket.** No row, a null or a 0 keeps the
    last number read, and the note says so. The row goes **down** after
    `R2_STORAGE_UNREAD_MAX_S` (6 hours) without one. After a restart there is no last number, so
    the note reads `storage not read yet` and the same limit applies.
  - `verdicts/storage.py` maps each `actionType` to a class. An unknown one counts as Class A, the
    stricter arm, and the message names it.
  - A success is cached for `R2_PROBE_INTERVAL_S` (1800 s). A failure is not, because these calls are
    free. A 200 with a populated `errors` array, such as from an under-scoped token, is an error and
    not zero usage.
  - **Limit:** the free tier is per account, but the query filters by `bucketName`. With a second
    bucket, remove that filter rather than raise the thresholds.
  - Behind `wan_reachable`. An empty account id, token or bucket disables it.
- **`r2_etcd_lock`** proves R2's lock over `etcd-snapshots/` by its effect, because R2's S3 API cannot
  read the rule (`files/checks/r2.py:check_r2_etcd_lock`).
  - **How:** once a day it uploads today's canary and tries to delete an earlier one younger than the
    lock (today's on a first run). `up` when R2 answers 409 `ObjectLockedByBucketPolicy`.
  - **Down** as `lock missing` when the delete succeeds, as `lock outlasts its age` when R2 refuses
    to delete a canary older than `R2_ETCD_LOCK_DAYS` (7), and as `request refused` on any other
    answer. See `longhorn-backup-tiering`, *The R2 lock canary*.
  - **A canary must be zero bytes.** k3s lists every non-empty object under the prefix as a ready
    snapshot, which would hide a stale one from the backup health check.
  - An `up` or a `down` or a 4xx is cached (a day, or an hour once confirmed). A transport failure,
    5xx or 429 is retried on the next cycle.
  - **Limit:** it does not see a rule widened over `longhorn/`. Behind `wan_reachable`.
- **`cloudflare_ips_drift`** compares Cloudflare's two published range pages with
  `CLOUDFLARE_IPS_EXPECTED`, the `cloudflare_ips` allowlist that Traefik trusts and whose IPv4 half
  netpol-baseline admits.
  - **Down** on a difference, a page with fewer than 10 ranges or a fetch with no answer. **To fix:**
    update `cloudflare_ips`. The row clears one cycle later.
  - A success is cached for a day. An empty expected list disables it.
- **`ha_trusted_proxies`** compares Home Assistant's stored HTTP settings, the `stable` slot of the
  admin-only `http/config` websocket command, with `HA_TRUSTED_PROXIES_EXPECTED` (`k3s_pod_cidr` plus
  `cloudflare_ips`).
  - **Down** when a range is missing or extra, when `use_x_forwarded_for` or `ip_ban_enabled` is off,
    or when the read fails, including on a non-admin token.
  - HA keeps these values outside git, so this is the only check on them
    (`k8s/roles/home-assistant/docs/platform.md`, *HTTP settings live in HA's storage*). After a
    Cloudflare range change, this row stays red until HA's store follows.
  - Its rule's `for: 10m` rides out an HA restart. An empty URL, token or list disables it.
- **`ha_repairs`** reads Home Assistant's Repairs list over the websocket client the row
  above uses, with the `repairs/list_issues` command.
  - **Down** while a notice that nobody ignored is listed, or when the read fails. The DOWN line
    names each notice's integration and issue. **To clear:** fix or ignore the notice under
    Settings, Repairs.
  - Its rule is a warning that repeats daily and never escalates. Its `for: 10m` rides out an HA
    restart. An empty URL or token disables it.
- **`healthchecks_drift`** compares the Healthchecks.io console with
  `monitor_bridge_healthchecks_expected`.
  [Healthchecks.io Missed-Run Alerts](../alerting/healthchecks-io-deadman.md) has the table and the
  fix. A console check nobody documented is named and does not page (the `DECIDED:` in
  `healthchecks_verdict`). A paused documented check is down. One never pinged is named in the
  note and stays up. Behind `wan_reachable`. An empty key or list disables it.
- **`dotfiles_mac_test`** watches for dotfiles changes that landed without their Mac test. GitHub
  sometimes has no Mac runner, and that repo's `mac-retry.yml` runs the test on main afterwards.
  - **Down** when the test failed on main, or the oldest landing without one is older than
    `DOTFILES_MAC_TEST_MAX_WAIT_S` (a day). The message names every landing since the last pass.
  - A failed read holds for `DOTFILES_CI_UNREADABLE_CONSECUTIVE` cycles (an hour). Behind
    `wan_reachable`. An empty `DEPLOY_PIPELINE_GITHUB_TOKEN` disables it.
- **`uptime_robot_monitors`** requires each monitor in `monitor_bridge_uptime_robot_monitors` to exist
  and not be paused. A monitor that is down is Uptime Robot's own page.
  [Uptime Robot Monitors](../alerting/uptime-robot-monitors.md) has the table and the steps. A success
  is cached for a day, and a failure is retried every cycle. Behind `wan_reachable`. An empty key or
  list disables it.
- **`domain_registration`** reads the domain's RDAP record from the .com registry at
  `DOMAIN_RDAP_URL`.
  - **Down** only when the read fails or the record has no `expiration`. It is retried every cycle,
    and the cached date survives.
  - **The expiry date pages from two rules**, on `homelab_domain_registration_expiry_days`:
    `DomainRegistrationExpiringSoon` warns at 25 days, when Cloudflare's auto-renew at about 30 days
    is overdue, and `DomainRegistrationExpiring` pages at 14.
  - A success is cached for a day. Behind `wan_reachable`. An empty URL disables it.
- **`ha_heartbeat`** watches Home Assistant's automation scheduler. An HA automation stamps
  `input_datetime.ha_heartbeat` every minute, and the check reads it over HA's REST API.
  - **Down** when the stamp is older than `HA_HEARTBEAT_MAX_AGE` (300 s) or the API is unreachable,
    for `HA_CONSECUTIVE` (2) cycles, because a redeploy takes HA away for about 120 s. This catches
    an HA that answers HTTP while its scheduler is stuck.
  - **It also goes down on a `Banned IP` log line** in the last `HA_BAN_WINDOW` (1h), with no streak.
    HA bans the peer address, so a burst from inside the cluster bans an infrastructure IP, and
    whatever shares it is locked out while HA keeps serving.
  - **Limit: green means no ban was issued in the window, not that no IP is banned.** HA logs a ban
    once, and a ban reloaded at restart logs nothing. When `HomeAssistantAutomationsStalled` fires
    for a ban, read `/config/ip_bans.yaml` by hand. Do not wait for the alert to clear.
  - The check is not gated on Loki, so a Loki outage cannot silence the heartbeat. The ban arm reads
    a Loki error as no ban. An empty `HA_URL` or `HA_TOKEN` disables the check.
- **`speedtest`** reads speedtest-tracker's `/api/v1/results`.
  - **Down** in this order: a failed newest result; a newest result older than
    `SPEEDTEST_MAX_AGE_H` (14h, against a 6h schedule), which is the only sign of a dead scheduler;
    or `SPEEDTEST_FLOOR_CONSECUTIVE` (2) results in a row under 100 Mbps. A failed or empty result
    breaks that run.
  - **The floor** is about the fifth percentile of 95 runs on the pinned server 41671 (median 869
    Mbps). It also shows a pinned server that has gone bad.
  - A failed fetch waits `SPEEDTEST_CONSECUTIVE` cycles.
  - The bridge must be in speedtest's `netpol_from` list in `hosts/daniel-box/vars.yml`.
  - It reads the REST API, not Prometheus, because the scrape has no result timestamp and needs a
    hand-set UI toggle (the `# DECIDED:` at the fetch in `checks/host_edge.py`).
- **`wan_reachable`** is the gate for the internet checks. It fetches the two URLs of
  `estate/vars.yml:wan_probe_urls` by hostname, stopping at the first answer.
  - **Down only when neither answers**, so one provider's outage suppresses nothing. It never uses an
    IP address, which would stay green through a DNS outage.
  - It suppresses `discord`, `r2_usage`, `r2_etcd_lock`, `cloudflare_ips_drift`,
    `healthchecks_drift`, `domain_registration`, `dotfiles_mac_test` and `uptime_robot_monitors`.
    `b2_reachable` is a gate itself, so a WAN outage turns both gates down.
  - **Host crons** use `wan_reachable` in
    `hosts/components/check-lib/files/homelab-check-lib.sh` on an internet failure, and report
    `skipped: WAN unreachable` as `up`. The CrowdSec home-address job probes the same URLs in
    `home_ips_discover.py`. A test holds the bridge's `WAN_PROBE_DEFAULT` to the same list.
  - An empty `WAN_PROBE_URLS` disables the gate.
- **`discord`** verifies the two Discord webhooks with a GET, which posts no message:
  `monitor_discord_webhook_url` for Alertmanager, and `discord_alert_webhook` for Flux errors,
  promotion holds, host job failures and the Renovate digests.
  - **Down** if either is invalid, naming which. A rotated or deleted webhook otherwise makes those
    alerts fail silently.
  - **It also logs in to the alert email account** (`email_backstop`), so a revoked app password
    pages over Discord. A success is cached for `EMAIL_PROBE_INTERVAL_S` (6h), because Gmail flags
    frequent logins.
  - A failure waits `DISCORD_CONSECUTIVE` (2) cycles. An empty webhook URL or `SMTP_PASSWORD`
    disables that part.
  - **Limit:** it does not prove that a route sends to the webhook.
    `tests/services/alertmanager/test_alertmanager_routing.py` checks the routing tree.
- **`long_mute`** posts one line to the Alertmanager webhook when a mute has been active for 23 of
  the last 24 hours. It posts the line itself, because a mute can cover any alert.
  - The line goes out once for each mute. A bridge restart during a mute sends it again.
  - **Down** when Discord refuses the line. The next cycle posts it again.
  - **Measured 2026-12-28:** over the 25.7 days that Prometheus held, it would have posted twice.

## Where other checks went

Checks on host files, metrics and logs are not bridge rows. These rules cover them:

| Subject | Where it pages |
|---|---|
| Scrape targets and the log shipper | the `scrape-targets` and `log-pipeline` rule groups |
| TLS expiry and Traefik errors | the `edge` rule group (`files/rules/edge.yaml`) |
| Container restarts, out-of-memory kills, CPU throttling | the `container-checks` rule group |
| Volumes, snapshots, read-only mounts, etcd size | the `storage` rule group (`files/rules/storage.yaml`) |
| Disk, memory, temperature, UPS and the Pi's pressure | the `hosts` rule group (`files/rules/hosts.yaml`) |
| Error lines in workload logs | `WorkloadLogErrors` in `k8s/roles/loki-homelab/files/rules/homelab-logs.yaml` |

The rule files' comments and `DECIDED:` markers hold the reason for each threshold. `WorkloadLogErrors`
is a Loki rule, so it never appears in Prometheus `ALERTS` and `probe.py health` cannot see it. Read
`loki_prometheus_rule_*` and the ruler's notification counters instead. It fires above 20 matching
lines per container in an hour.

`PiMemoryLow`, `PiDiskFull`, `PiFilesystemReadOnly` and `PiMetricsMissing` are separate Pi rules,
because a 90% memory floor on a 456 MB box would fire with 45.6 MB free.

## Check mechanics, and what set each number

- The pod-count, target and route checks use `prom_vector()`, which keeps series labels, so the alert
  names the failing one. The others use `prom_scalar()`.
- **A `startup_grace` row holds nothing in the bridge.** Its rule carries `for: 10m`, which rides out
  the weekly reboot. The rules of the gates and their dependents carry it too, so one bad cycle never
  pages.
- Thresholds are env-tunable in `templates/config/env.yaml.j2`, the only place each value is written.
  A failed query or unreachable source makes a check `down` with a message, so a broken exporter does
  not read green.

### Threshold defaults

Every value below is a literal in the template, so a change there moves this table on the next
`gen_doc_fragments.py` run. A key rendered from a role variable or a secret is not listed.
`*_CONSECUTIVE` is a count of cycles at `INTERVAL` seconds each.

--8<-- "assets/generated/fragments/bridge-thresholds.md"


## Traps: the incidents behind the rules

The rules are in the role `CLAUDE.md`. These are the reasons.

### kube-state-metrics sanitizes resource names into labels

`kubectl describe node` prints `devic.es/dri`, and kube-state-metrics emits `devic_es_dri`, because
every character outside `[a-zA-Z0-9_]` becomes `_`. A query with the Kubernetes name matches nothing,
and a check that fails closed cannot tell that from a missing resource. `K8sExtendedResourceMissing`
writes the sanitised label (`tests/services/media/test_dri_resource_name_agrees.py`). Before you trust
a metric check, run its exact query against live Prometheus and confirm it returns rows, because unit
tests mock the payload.

### The k8s log streams have no `app` label

`kubectl` selects pods with `-l app=home-assistant`, but Alloy's streams carry `container`, `pod`,
`job`, `machine`, `namespace`, `service_name`, `stream` and `filename`, and no `app`. A selector with
`app` matches nothing. **A fail-closed check pages on a typo, and a fail-open check goes green on
one.** Run a new selector against live Loki over a window with a known event. `tests/_loki_streams.py`
and `test_loki_selectors_use_real_stream_labels` pin the bridge's selectors, and
`tests/services/scraping/test_loki_stream_labels.py` pins the ruler's.

### The runtime stamps the log lines; `bridge.common.log` does not

Pass `--timestamps` to `kubectl logs` when building a timeline, and read the prefix as UTC. A
container that sets `TZ=America/Chicago` and stamps its own lines prints local time, so compare one
line with `date -u` first.

## Why it works this way

- **2026-07-01.** A poisoned fake-episode release sat in the Sonarr queue for a day with no page.
- **2026-08-02.** B2 passed its transaction cap while checks of the last successful run stayed green
  for over nine hours. `b2_reachable` asks B2 directly.
- **2026-08-30.** The B2 gate cached a DNS failure and stayed down 25 minutes after an 8-minute
  outage, so a failure that never reached B2 is retried sooner.
- **2026-09-18.** One WAN outage turned many checks red at once, so the WAN gate exists.
