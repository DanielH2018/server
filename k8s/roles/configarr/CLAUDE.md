# configarr — sole Sonarr/Radarr guide-syncer

The homelab's only quality-profile/custom-format syncer, using
[Configarr](https://configarr.de) — a recyclarr-compatible syncer that ALSO supports local
custom-format definitions, where recyclarr is TRaSH-guide-only. It holds the two guide-backed
profiles the retired `recyclarr` role synced, plus Sonarr's "Anime" profile
(`k8s/roles/configarr/templates/config/config.yml.j2`).

## Why the Anime local CFs exist

Sonarr parses quality and codec from the release **title** at grab time, so no codec custom
format can catch a title that lies, and the only pre-grab lever is **release-group
reputation**.

**HISTORY —** A `[NTRX] … (BD Remux 1080p AVC …)` grab in 2026-07 shipped a long-GOP HEVC
x265 re-encode instead, which made Jellyfin buffer and seek slowly.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=configarr` gates the rollout
- **Image:** `ghcr.io/raydak-labs/configarr` (`configarr_k8s_image`)
- **Route:** none (no `templates/ingressroute.yaml.j2`)
- **Claims:** none (no PVC)
<!-- /generated_from -->

- **Flux applies it.** Its `containers_list` entry is
  in `k8s/services.yml`, so nothing applies it by hand. A merged change
  reaches the cluster when `promote` publishes and verifies the next bundle.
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
  because that run performs the reconcile. `pi-peer-backup`'s gate run does not count toward
  its dead-man monitor, and that role's CLAUDE.md has the other side of the choice.
  `tests/services/alert_rules/test_pod_producer_rule_literals.py` pins the name pattern and
  the age limit to the role.
- **A Loki rule judges the log, because the exit code can lie.** A sync can log an error and
  still exit 0, which `ConfigarrSyncFailed` reads as a success. `ConfigarrSyncLoggedError`, in
  `k8s/roles/loki-homelab/files/rules/homelab-logs.yaml`, fires on any line with an `ERROR` or
  `FATAL` level prefix in the configarr container's log over the last 26h. The pattern is
  anchored to the line start, so the `Error CFs: 0` count inside an INFO line never matches.
  The alert stays firing until the error line is 26h old, even after a clean sync.
  `tests/services/alert_rules/test_pod_producer_rule_literals.py::test_the_configarr_rules_name_what_the_role_renders_is_clean`
  pins the window to `configarr_k8s_max_age_hours` and the pattern to configarr's line shapes.
- **`flux_cronjob_gates` in `defaults/main.yml` names the gate Job.** The renderer copies the
  CronJob's `jobTemplate` into `configarr-verify` as `configarr-deploy-gate-<spec digest8>`.
  It replaced the `k8s/cronjob-gate` run at configarr's flip. The gate is a post-apply
  mutation whose `homelab/rerun-safe` names
  `k8s/roles/configarr/tests/test_configarr_gate.py::test_a_second_sync_reports_no_change`.
  `k8s/roles/configarr/tests/test_configarr_gate.py::test_the_reconcile_gate_is_a_rerun_safe_mutation_the_sync_rules_count`
  matches the rendered gate Job's name against the rules' pattern.
- **A failed sync holds the revision.** A sync that exits non-zero fails `configarr-verify`,
  and the revision does not pass its soak. The copy carries no ownerReference to the CronJob, so `concurrencyPolicy:
  Forbid` no longer keeps a scheduled 04:30 firing off a gate run; the sync converges, so an
  overlap writes nothing twice.

## Scope — what configarr manages

`delete_unmanaged_custom_formats` is **OFF** everywhere
(`k8s/roles/configarr/templates/config/config.yml.j2`): Configarr never deletes a CF it did
not create.

- **Sonarr `WEB-1080p` profile** — guide-backed, via recyclarr `include:` templates
  (`sonarr-v4-quality-profile-web-1080p` / `sonarr-v4-custom-formats-web-1080p`).

- **Radarr `HD Bluray + WEB` profile** — guide-backed, via recyclarr `include:` templates
  (`radarr-quality-profile-hd-bluray-web` / `radarr-custom-formats-hd-bluray-web`).

- **Sonarr `Anime` profile** — the operator's own scheme: **52 scored bespoke
  `Anime Profile N_N_N` custom formats**, plus TRaSH-style CFs (WEB tiers, streaming tags,
  `Bad Dual Groups`, …). Configarr manages **only** these four local CFs and their scores here:

  | Local CF | Match | Score in Anime | Effect |
  |---|---|---|---|
  | `Fake/Mislabeled Remux Groups` | release group `^(NTRX)$` | **-10000** | rejected (profile `minFormatScore=0`) |
  | `Trusted Anime Groups` | `^(TTGA)$`, `^(LostYears)$` | **+200** | preferred on upgrade |
  | `Anime English-Sub Groups` | `^(SubsPlease\|Erai-raws\|ASW\|EMBER\|ToonsHub)$` | **+300** | prefer releases that ship English softsubs |
  | `Anime Multi-Sub / Dual-Audio (title)` | release title `Multi-Sub`/`Dual-Audio` | **+100** | milder English-sub preference by title tag |

  The two English-sub CFs are **positive-only** by design: with `minFormatScore=0` a negative
  score would reject a subs-less release outright, breaking the intended "grab raw when it's the
  only option, then let Bazarr/Whisper add subs" fallback. Configarr reconciles the four local
  CFs above and nothing else — the 52 bespoke CFs and their scores are untouched.

  **`cutoffFormatScore` is 400, set in Sonarr's DB — NOT Configarr (2026-07-17).** A raw grab
  loses the +300/+100 English-sub bonus, so it scores in the low hundreds, stays under the
  cutoff and keeps upgrading until Sonarr finds a subbed release. **Only the +300
  `Anime English-Sub Groups` path is guaranteed to clear 400** — a listed-group sub lands ≥400,
  and a release that trips only the milder +100 title CF scores ~105 and stays *permanently*
  upgrade-eligible. That is intended: the cutoff stays 400 so such an episode keeps searching.
  The accepted cost (2026-07-18 review) is ongoing RSS/search churn for it plus a hard delete
  on each upgrade — Sonarr's recycle bin is off, so an upgrade has no undo. The live CF
  definitions stay in Sonarr's DB (on its Longhorn PVC, backed up to B2).
  `k8s/roles/configarr/files/baseline/anime-profile.json` is a read-only snapshot of the Anime
  profile and its CF scores, and `anime-cf-scores.json` beside it lists the 52 non-zero scores
  — this repo's only git record of them, documentation rather than something applied.

**Accepted trade-off from the recyclarr port:** `include:`'s `reset_unmatched_scores` makes
Configarr authoritative for scores *inside the guide profiles it syncs*, which is why the
cutover reset 3 Radarr CFs from a stray `-10000` to `0`. The guide profiles are the source of
truth now, and this reaches only `WEB-1080p` and `HD Bluray + WEB` — never the bespoke Anime
scheme.

**To extend the Anime defense:** add release groups to the `^(NTRX)$` alternation, or a new
local CF, in `templates/config/config.yml.j2`. A `quality_profiles` block for the Anime
profile would make Configarr authoritative over it and revert UI edits, so weigh that against
the bespoke scheme first.

## Editing

- Sync config: `templates/config/config.yml.j2`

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
