# autofix-bridge — generic auto-remediation (the writer twin of monitor-bridge)

The homelab's **auto-remediation home** — where a read-only monitor-bridge signal earns a
sanctioned automatic *fix* (`k8s/roles/autofix-bridge/files/autofix.py`).

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=autofix-bridge` gates the rollout
- **Image:** `python` (`k8s_python_image`)
- **Route:** none (its builder writes no `ingressroute.yaml`)
- **Claims:** none (no PVC)
<!-- /generated_from -->

## What belongs here

Remediation of an app's runtime state lives here: a queue record, a download, a release to
blocklist. Reconciliation of a role's own config stays with that role, as `prowlarr-app-keys`,
`qbittorrent-prefs-check`, `karakeep-archive-pruner`, `crowdsec-home-ips` and
`dri-admission-reaper` do. A new remediation is an actuator in one of the two planes below,
never a CronJob of its own.

## The exporter's `check` label is `arr-autoblock` on purpose, so a grep hit on it is not a missed rename

**RENAME GOTCHA — don't "fix" it:** the exporter's `check` label is `arr-autoblock`, not
the container's name, because it names the *check* and the rules select it. A grep hitting
`arr-autoblock` here is CORRECT, not a missed rename.

## Never fork a second copy of a shared module here, and a setting never goes in the Secret

- Sidecar: `files/autofix.py` and the Lidarr actuators' `files/lidarr_stalls.py`,
  `files/lidarr_backlog.py` and `files/lidarr_imports.py`, mounted from a ConfigMap along
  with monitor-bridge's `bridge/common.py` and `scripts/lib/check_exporter.py`, the check
  exporter, at `lib/check_exporter.py`.
  **Never fork a second copy of either shared module here**; edit it where it lives.
  `builder.py:script_configmap` embeds every module `autofix.py` imports into the rendered ConfigMap
  `autofix-bridge-script`, so an edit to any of the six changes this role's render, and an
  edit to `check_exporter.py` rolls the crowdsec and monitor-bridge pods too. The renderer's restart annotation (`RESTART_ANNOTATION` in
  `scripts/renderer/renderer_lib/restart.py`) hashes the ConfigMap into the pod template. `scripts/renderer/tests/manifests/test_renderer_autofix_bridge_script.py` holds both the
  embed and the checksum.
- Manifests: `builder.py:deployment`, which carries every setting as an `env` value,
  the `autofix-bridge-env` Secret from
  `k8s/roles/autofix-bridge/defaults/main.yml:render_secrets`, which carries only the
  credentials, and
  `builder.py:script_configmap`. A setting never goes in the Secret: Flux's typed patch
  reads a Secret's quoted `"300"` back as a number and refuses it.
- The two fake-remux crons live in `hosts/components/fake-remux/files/`;
  `docs/monitoring/alerting/autofix-bridge-actuators.md` carries the command that runs either by hand safely.
- Tests: `uv run pytest k8s/roles/autofix-bridge/tests` and `uv run pytest
  hosts/components/fake-remux/tests`.

## The journald cap is not owned here, because a `60-` drop-in from elsewhere would override it

The `host-tuning` component ships it as
`/etc/systemd/journald.conf.d/50-homelab.conf` (`hosts/components/host-tuning/component.yml`).
systemd merges drop-ins last-wins-by-filename, so a `60-` drop-in from anywhere else would
silently override it.

## Don't re-propose the rejected auto-fix candidates

Prowlarr indexers, b2, recyclarr
and targets were surveyed and refused (`docs/monitoring/alerting/autofix-bridge-actuators.md`).

## Autonomous-role contract (it changes state with no human in the loop)

This is a **change-producing autonomous role**, so its authority is written down and a change
here must satisfy this summary.

- **Scope / exclusions:** *arr queue remediation, Lidarr's dead torrents, Lidarr's backlog
  search, Lidarr's failed imports and fake-remux replacement, and nothing else. The
  failed-import actuator acts **only** on an item whose every message is a match failure
  (`k8s/roles/autofix-bridge/tests/test_lidarr_imports.py::test_a_failure_that_is_not_a_match_failure_is_left_alone`),
  so a full disk or a permission error is never blocklisted. It **never** imports onto an
  album that is already complete, and onto a partial album it imports only the tracks the
  library lacks
  (`k8s/roles/autofix-bridge/tests/test_lidarr_imports.py::test_a_download_for_a_partial_album_imports_only_the_tracks_it_lacks`).
  It **never** blocklists a download whose files Lidarr's
  history shows imported: that one is dismissed
  (`k8s/roles/autofix-bridge/tests/test_lidarr_imports.py::test_an_import_that_still_shows_failed_is_dismissed_once_history_shows_it_imported`).
  A download of several albums is one item: one command imports every album that fits, and only
  a download none of whose albums fits is blocklisted
  (`k8s/roles/autofix-bridge/tests/test_lidarr_imports.py::test_a_download_of_two_albums_is_imported_by_one_command`,
  `k8s/roles/autofix-bridge/tests/test_lidarr_imports.py::test_a_download_none_of_whose_albums_fits_is_blocklisted_once`).
  An item Lidarr answers with an HTTP error or a timeout stays for a later cycle and fails the
  cycle's verdict, and the items after it are still handled
  (`k8s/roles/autofix-bridge/tests/test_lidarr_imports.py::test_an_item_lidarr_fails_on_is_reported_and_the_next_is_imported`).
  It counts toward `MAX_ACTIONS_PER_CYCLE`, and later cycles take it after every item that failed
  longer ago or not at all
  (`k8s/roles/autofix-bridge/tests/test_lidarr_imports.py::test_items_that_keep_timing_out_fill_one_cycle_and_then_let_the_next_through`).
  The backlog search sends one
  `AlbumSearch` for at most `BACKLOG_BATCH` missing albums, and **never** while any missing
  album was searched within `BACKLOG_INTERVAL`
  (`k8s/roles/autofix-bridge/tests/test_lidarr_backlog.py::test_an_album_searched_within_the_interval_holds_the_whole_batch`)
  or before this process's own last batch is an interval old
  (`k8s/roles/autofix-bridge/tests/test_lidarr_backlog.py::test_the_process_waits_out_the_interval_even_when_lidarr_records_no_search`).
  It **never** sends Lidarr's `MissingAlbumSearch`, which searches every missing album at
  once. **Never** a Lidarr torrent that has run under 2 hours or
  received data in the last hour, and never one outside qBittorrent's `lidarr` category
  (`k8s/roles/autofix-bridge/files/lidarr_stalls.py:is_dead`).
  **Never** a delete before the replacement is ffprobe-verified genuine
  (`hosts/components/fake-remux/tests/test_fake_remux_replace_logic.py::test_advance_fake_replacement_blocklists_and_retries_original_untouched`),
  **never** a legit
  in-progress download — the sidecar acts on a bare `trackedDownloadStatus=error`
  (`k8s/roles/autofix-bridge/tests/test_autofix.py::test_candidate_hard_bad_status_error`), which at
  the pinned *arr versions only `RejectedImportService` writes, and a client or VPN outage
  empties the queue rather than filling it with errors (`k8s/roles/autofix-bridge/files/autofix.py:is_candidate`).
  **Never** a Sonarr title hold: an `importBlocked` item whose every message is a
  self-clearing title hold is not a candidate
  (`k8s/roles/autofix-bridge/tests/test_autofix.py::test_title_hold_import_blocked_is_not_a_candidate`).
- **Mode (per actuator, explicit + reversible):** sidecar `DRY_RUN` (live, in
  `k8s/roles/autofix-bridge/builder.py`) and fake-remux
  `FAKE_REMUX_REPLACE_MODE` (off/shadow/live, run `live` by
  `hosts/daniel-box/vars.yml:autofix_fake_remux_replace_mode`). Returning either
  plane to report-only is one env flip, merged (the sidecar's reaches the pod through
  `promote`) or deployed (fake-remux's through daniel-box's package) — preserve that.
- **Authoritative sources:** the *arr `/api/v3/queue` (`k8s/roles/autofix-bridge/files/autofix.py:run_arr_queues`),
  Lidarr's `/api/v1/queue` with qBittorrent's `torrents/info` and `transfer/info`
  (`k8s/roles/autofix-bridge/files/lidarr_stalls.py:scan`), and ffprobe truth, never a
  cached guess.
- **Abort valves:** `GRACE_CYCLES`, plus `MAX_ACTIONS_PER_CYCLE` / `MAX_PER_SCAN` — a mass
  match reads as a systemic cause, so it acts on **none** and alerts. The sidecar alerts once
  per change of the held set, not every cycle
  (`k8s/roles/autofix-bridge/tests/test_autofix.py::test_run_once_held_branch_makes_zero_mutating_calls`,
  `hosts/components/fake-remux/tests/test_fake_remux_logic.py::test_seed_ledger_adds_new_and_blasts_over_cap`).
  The Lidarr actuator keeps its own streaks and drains instead: past the cap it removes the
  longest idle and leaves the rest to the next cycle
  (`k8s/roles/autofix-bridge/files/autofix.py:DECIDED: Lidarr drains up to the cap`). Its
  systemic-cause valve is the DHT count: under 10 nodes it removes nothing
  (`k8s/roles/autofix-bridge/tests/test_lidarr_stalls.py::test_too_few_dht_nodes_removes_nothing_and_restarts_the_streaks`).
- **Required evidence:** every cycle records a verdict a monitor reads. The sidecar exports
  it to Prometheus (`k8s/roles/autofix-bridge/files/autofix.py:report_cycle`), and each
  fake-remux cron writes a `{ts,ok,msg}` state file that `fake-remux-health` reads
  (`hosts/components/fake-remux/files/fake_remux_lib/fake_remux_scan.py:write_state`). A
  live action is Discord-alerted. No silent mutation.
- **Next-run review:** before widening scope or flipping a plane to `live`, read the last
  run's outcomes (`outcomes.jsonl`, the Discord log).

## Two actuator planes (the load-bearing design point — don't merge them)

1. **Containerized HTTP-API plane** — the zero-privilege sidecar (`files/autofix.py`), which
   polls the *arr queues and auto-blocklists stuck or poisoned items. Its third actuator,
   `files/lidarr_stalls.py`, removes Lidarr's dead torrents; an empty `LIDARR_API_KEY` turns
   that one off alone. Its fourth, `files/lidarr_backlog.py`, searches Lidarr's indexers for
   a batch of missing albums every few hours, because Lidarr itself searches an album only
   when it is added; `BACKLOG_BATCH=0` turns it off alone. Its fifth,
   `files/lidarr_imports.py`, imports each album of a failed Lidarr import whose files fit one
   release, and blocklists a download that fits none. **LIVE
   (`DRY_RUN=false`)**, bounded by `GRACE_CYCLES=3`,
   `MAX_ACTIONS_PER_CYCLE=5` and `DANGEROUS_MSG_PATTERNS`. A fourth valve,
   `CLIENT_ERROR_PATTERNS`, is retired as inert at the pinned *arr
   versions, and **an *arr bump re-opens that**: re-check the three premises in
   `docs/monitoring/alerting/autofix-bridge-actuators.md` first.
2. **Host plane** — the two fake-remux crons, doing work the locked-down container cannot
   (host ffprobe on the media files), each writing a state file `fake-remux-health` reads into
   a textfile. A failed verdict of either pages nobody. Both run as `sys_user`, never root.
   - **The scan never deletes or re-searches**: it flags a file whose quality claims a Remux
     but whose video stream is a re-encode, and seeds the ledger. It ffprobes the file on the
     host, under `media_volume_host_path`.
   - **The reconcile searches first and deletes last** — it grabs a candidate, waits for the
     download, ffprobes it, and **only then** deletes the fake and lets Sonarr import.
     `FAKE_REMUX_REPLACE_MODE` gates it; the template default is `shadow`, but **daniel-box
     runs `live`** by inventory override and that is the intended setting. Don't "restore" it.
   - **disk-autoprune is retired, with no successor.** Nothing prunes disk on the
     cluster nodes, so monitor-bridge's Root Disk pager is alerting without remediation —
     deliberately.

`docs/monitoring/alerting/autofix-bridge-actuators.md` has each actuator's mechanics, the evidence that retired
`CLIENT_ERROR_PATTERNS`, the tunables and the policy file's selection knobs.

## Where it runs, what it reaches and how Flux applies it

- **Stdlib only**, no web UI, no Authelia
- **Host:** daniel-box — pinned by `nodeSelector`, so a daniel-server drain or cold boot
  cannot take the remediation loop down with it
- **Reaches:** `sonarr:8989`, `radarr:7878` and `lidarr:8686` (queue read, blocklist and
  search writes), `qbittorrent:8080` (torrent and DHT reads for the Lidarr actuator) and the
  *arr Discord webhook
- **Depends on:** sonarr, radarr, lidarr and qbittorrent, at runtime
- The Deployment is `Recreate` with one replica, so a roll stops the loop until the new pod
  starts. It has no readinessProbe, so the Kustomization's `wait` reads the pod Ready as soon as
  its container starts.
- **The env Secret substitutes from `homelab-cluster-vars`.** The Discord webhook and
  the Sonarr, Radarr, Lidarr and qBittorrent API keys are `${<key>}` placeholders in the published
  render. Flux substitutes the values from the `homelab-cluster-vars` Secret, which it
  decrypts from `secrets/cluster-vars.sops.env`. The Kustomization depends on
  `cluster-vars`, so a rotated value is live before autofix-bridge reconciles, and the restart
  checksum rolls the pod. A rotation reaches the cluster only through `cluster_vars.py write`.
- **Its rollout.** The Kustomization's `wait` holds the rollout. The restart checksum the
  renderer stamps on the Deployment rolls the pod.

## The cycle's verdict is exported on `CHECK_EXPORTER_PORT`, and a cycle that raises records 0

`files/autofix.py` serves
`homelab_check_success`, `homelab_check_last_run_timestamp_seconds` and
`homelab_check_deadline_seconds`, labelled `check="arr-autoblock"`, on
`CHECK_EXPORTER_PORT` through the shared `scripts/lib/check_exporter.py`. The `autofix-bridge` item on this
role's `containers_list` entry renders the scrape job, the Service
`builder.py` writes and the container port. A cycle that raises records 0. The `pods` rule group (`ArrAutoBlockFailing`,
`AutofixBridgeDown`, `AutofixBridgeStale`) reads it and pages.
