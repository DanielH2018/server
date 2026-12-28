# configarr — sole Sonarr/Radarr guide-syncer

The homelab's only quality-profile/custom-format syncer, using
[Configarr](https://configarr.de) — a recyclarr-compatible syncer that ALSO supports local
custom-format definitions, where recyclarr is TRaSH-guide-only. It holds the two guide-backed
profiles the retired `recyclarr` role synced, plus Sonarr's "Anime" profile
(`k8s/roles/configarr/templates/config/config.yml.j2`).

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=configarr` gates the rollout
- **Image:** `ghcr.io/raydak-labs/configarr` (`configarr_k8s_image`)
- **Route:** none (its builder writes no `ingressroute.yaml`)
- **Claims:** none (no PVC)
<!-- /generated_from -->

## Edit sync config in `templates/config/config.yml.j2`; merging deploys it through the gate Job

- Sync config: `templates/config/config.yml.j2`. The hand-made anime formats and their scores are
  the `configarr_k8s_anime_formats` table in `defaults/main.yml`.

- Refresh the Anime baseline snapshot:

  ```bash
  uv run python scripts/diagnostics/probe.py arr sonarr "/api/v3/qualityprofile" --json \
    | jq '.[]|select(.name=="Anime")' > k8s/roles/configarr/files/baseline/anime-profile.json
  ```

- Deploy: merge the change. `promote` publishes the revision, and Flux runs the gate Job
  `configarr-deploy-gate-<spec digest8>` in `configarr-verify`, so the edit syncs immediately.

- Verify a sync: `kubectl -n homelab get jobs -l app=configarr`, then `kubectl -n homelab logs
  job/<newest>` — a healthy run lists the managed CFs and reports no errors.

- Unit tests: `uv run pytest k8s/roles/configarr/tests`.

## Scope: `delete_unmanaged_custom_formats` stays OFF, and Configarr manages the Anime profile's formats and shape and every Sonarr profile's sizes

`delete_unmanaged_custom_formats` is **OFF** everywhere
(`k8s/roles/configarr/templates/config/config.yml.j2`): Configarr never deletes a CF it did
not create.

- **Sonarr `WEB-1080p` profile** — guide-backed, via recyclarr `include:` templates
  (`sonarr-v4-quality-profile-web-1080p` / `sonarr-v4-custom-formats-web-1080p`).

- **Radarr `HD Bluray + WEB` profile** — guide-backed, via recyclarr `include:` templates
  (`radarr-quality-profile-hd-bluray-web` / `radarr-custom-formats-hd-bluray-web`).

- **Both guide profiles also score `Fake/Mislabeled Remux Groups` at -10000.** Neither allows
  a Remux quality, so the CF rejects NTRX's other releases there. Their `minFormatScore` is 0.

- **Sonarr's `quality_definition: type: series` sets the sizes of every Sonarr profile but
  `Anime`, which takes TRaSH's `anime` preset.** Sonarr v5 keeps size limits in each quality
  profile's items, not in its quality definitions. Configarr resolves the TRaSH `series` sizes
  and writes them onto each profile on the server, the profiles it otherwise leaves alone
  included. The `Anime` entry under `quality_profiles` names `quality_definition: type:
  anime`, and configarr writes those sizes onto `Anime` instead. A quality the anime preset
  does not list, such as `Unknown` or `Raw-HD`, keeps its server size. Configarr writes after
  the profile sync, so a profile update that dropped the sizes is repaired in the same run.
  A size edited in the UI therefore reverts on the next sync. The log line
  `QualityDefinitions do not need update!` covers only the size-less global definitions. A
  size change appears in the Diff Report as `quality_sizes.<quality>.<field>`, and an
  unchanged run prints nothing about sizes. Radarr's quality definitions still carry sizes,
  so its block writes those.
  `k8s/roles/configarr/tests/test_configarr_gate.py::test_sonarr_sizes_come_from_the_series_preset_and_anime_from_the_anime_preset`
  fails if the render drops either preset, gives another profile a preset, or adds a
  per-profile size override.

- **Sonarr `Anime` profile** — the operator's own scheme, all of it in git. Its hand-made
  `Anime Profile N_N_N` custom formats are the `configarr_k8s_anime_formats` table, one row per
  format with its title pattern and score. An edit to one in Sonarr reverts on the next sync, so
  edit the table. Configarr also manages the profile's size limits, as above, its qualities and
  upgrade settings, below, and five more local CFs and their scores:
  `Fake/Mislabeled Remux Groups` (-10000, rejected because the profile's `minFormatScore` is
  0), `Raw TV Recordings` (-10000, rejected the same way), `Trusted Anime Groups` (+200),
  `Anime English-Sub Groups` (+300) and `Anime Multi-Sub / Dual-Audio (title)` (+100).
  `k8s/roles/configarr/docs/configarr-anime-profile.md` has the match and effect of each.

  **Raw TV recordings are rejected** (operator, 2026-12-25): an episode that exists only raw
  waits for a subtitled release. The two English-sub CFs stay **positive-only**, because an
  unlisted group can still ship English subs.

  **Configarr owns the profile's shape through its `quality_profiles` entry.** Configarr
  drops a profile entry that lacks `qualities` or `upgrade`, so the entry restates the
  allowed qualities, their order and groups, the `Bluray-1080p Remux` cutoff and the
  `cutoffFormatScore` of 300. A UI edit to the order, the groups, the cutoff or the cutoff
  score reverts on the next sync, so edit the template instead. The entry sets
  `reset_unmatched_scores: enabled: false`, so a score set in Sonarr on a format this config does
  not name survives. `files/baseline/anime-profile.json` snapshots the live profile, scores
  included, and
  `k8s/roles/configarr/tests/test_configarr_gate.py::test_the_anime_entry_restates_the_baseline_profile`
  fails if the entry or a score drifts from it.

  **Configarr never writes an `allowed` flag on its own.** It rewrites the profile's items
  only when the quality order, names or group ids differ from Sonarr's, and it does not
  compare `allowed`. A quality ticked or unticked in the UI therefore stays as the UI left
  it, and an `enabled` change in the template alone never reaches Sonarr. To change which
  qualities are allowed, make the same change in the Sonarr UI and in the template, then
  refresh the baseline snapshot. A drift in order has the opposite effect: configarr
  rewrites the items on every sync.

  **`cutoffFormatScore` is 300; keep it there**, so the first copy from an English-sub group is
  kept, and a release that trips only the +100 title CF stays upgrade-eligible and keeps
  searching. The same page has why, and the accepted cost of the hard delete on each upgrade.

**Accepted trade-off:** `include:`'s `reset_unmatched_scores` makes
Configarr authoritative for scores *inside the guide profiles it syncs*, so a score set in the
UI for a CF the config does not score there resets to `0`. A score the config sets, such as
the fake-remux `-10000`, persists. The guide profiles are the source of
truth, and this reaches only `WEB-1080p` and `HD Bluray + WEB`, never the Anime profile.

**To extend the Anime defense:** add release groups to the `^(NTRX)$` alternation, or a new
local CF, in `templates/config/config.yml.j2`. To change the profile's order or cutoff, edit
its `quality_profiles` entry there and refresh the baseline snapshot in the same PR; an
allowed-quality change also needs the edit in Sonarr, as above.

## Why the Anime local CFs exist

Sonarr parses quality and codec from the release **title** at grab time, so no codec custom
format can catch a title that lies, and the only pre-grab lever is **release-group
reputation**.

**HISTORY —** A `[NTRX] … (BD Remux 1080p AVC …)` grab shipped a long-GOP HEVC
x265 re-encode instead, which made Jellyfin buffer and seek slowly.

`Raw TV Recordings` reads the title instead, because a raw capture states what it is:
`(AT-X 1440x1080 MPEG2 AAC)`. The hand-made `Anime Profile 1_1_1` matches the channel name, so
such a capture scored 100 and cleared the profile's floor of 0.

- **It matches a title, not a group.** A broadcast channel or `MPEG2` beside a `WIDTHxHEIGHT`
  marks a capture, and a subtitle tag (`MultiSub`, `Eng Sub`, `VOSTFR`) exempts it. A raw
  capture whose title has neither shape is not caught: add its channel to the list.
- **It leaves raw web releases alone**, such as `(ABEMA 1920x1080 …)` or
  `(WEB-DL 1280x720 …)`. The ruling covers TV recordings only.

## How the role runs: a nightly CronJob, a gate Job per revision, and the alert rules that judge the sync

- **Host: daniel-box (k8s CronJob).** This role renders `templates/config/config.yml.j2` into
  the `configarr-config` Secret. Edit the config HERE.
- **No web UI** or Authelia; it targets the cluster sonarr/radarr
- **One-shot (ephemeral):** a nightly k8s CronJob, plus a gate Job that Flux runs from it in
  `configarr-verify` on every role revision, so a config change syncs immediately (below).
  No healthcheck, because it is a batch job, not a service.
- **Two Prometheus rules judge the sync from kube-state-metrics' Job series.**
  `ConfigarrSyncFailed` and `ConfigarrSyncStale` live in observability's
  `files/rules/pod-producers.yaml`. `ConfigarrSyncFailed` fires when the newest finished
  configarr Job failed. `ConfigarrSyncStale` fires when no Job has succeeded within
  `configarr_k8s_max_age_hours` (26h). kube-state-metrics exports no Job labels, so the rules
  select Jobs by name: the CronJob controller's `configarr-<minutes>` and the gate's
  `configarr-deploy-gate-<digest8>`. The rules count the gate's run like a scheduled one,
  because that run performs the reconcile.
  `tests/services/alert_rules/test_pod_producer_rule_literals.py` pins the name pattern and
  the age limit to the role.
- **A failed sync runs once more before anything pages.** `STOP_ON_ERROR` ends a run non-zero
  when an instance fails, so the Job's `backoffLimit: 1` starts a second pod, and the first
  instance that fails keeps the later ones from syncing in that run. `ConfigarrSyncFailed` holds
  10m, longer than the Job's deadline, so it judges the finished Job
  (`k8s/roles/configarr/tests/test_configarr_gate.py::test_the_reconcile_gate_is_a_rerun_safe_mutation_the_sync_rules_count`).
- **A Loki rule judges the log, because the exit code can lie.** A sync can log an error outside
  an instance's own result and exit 0, which `ConfigarrSyncFailed` reads as a success. `ConfigarrSyncLoggedError`, in
  `k8s/roles/loki-homelab/files/rules/homelab-logs.yaml`, fires when two pods each logged a
  line with an `ERROR` or `FATAL` level prefix over the last 26h, so a failed run and its clean
  second run stay quiet. The pattern is
  anchored to the line start, so the `Error CFs: 0` count inside an INFO line never matches.
  The alert stays firing until only one such pod is under 26h old, even after a clean sync.
  `tests/services/alert_rules/test_pod_producer_rule_literals.py::test_the_configarr_rules_name_what_the_role_renders_is_clean`
  pins the window to `configarr_k8s_max_age_hours` and the pattern to configarr's line shapes.
- **`flux_cronjob_gates` in `defaults/main.yml` names the gate Job.** The renderer copies the
  CronJob's `jobTemplate` into `configarr-verify` as `configarr-deploy-gate-<spec digest8>`.
  The gate is a post-apply
  mutation whose `homelab/rerun-safe` names
  `k8s/roles/configarr/tests/test_configarr_gate.py::test_a_second_sync_reports_no_change`.
  `k8s/roles/configarr/tests/test_configarr_gate.py::test_the_reconcile_gate_is_a_rerun_safe_mutation_the_sync_rules_count`
  matches the rendered gate Job's name against the rules' pattern.
- **A failed sync holds the revision.** A sync that exits non-zero fails `configarr-verify`,
  and the revision does not pass its soak. The copy carries no ownerReference to the CronJob, so `concurrencyPolicy:
  Forbid` does not keep a scheduled 04:30 firing off a gate run; the sync converges, so an
  overlap writes nothing twice.
