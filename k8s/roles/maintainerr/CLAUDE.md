# maintainerr — rule-driven library cleanup through Sonarr, Radarr and Jellyfin

Maintainerr collects the titles its rules match into a collection, holds each one for the
collection's set number of days, then acts on it through Sonarr or Radarr. See
repo-root `CLAUDE.md` for shared conventions.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=maintainerr` gates the rollout
- **Image:** `ghcr.io/maintainerr/maintainerr` (`maintainerr_k8s_image`)
- **Route:** `maintainerr.<domain>` · `maintainerr.local.<domain>`, Authelia two_factor
- **Claim:** `maintainerr-data` (weekly -> B2 (default target))
<!-- /generated_from -->

- **It is the only tool that removes titles by rule.** Sonarr and Radarr also delete the old
  file on an upgrade, with no recycle bin; the app's History gives the reason for each deleted
  file. Two deleters on one library act on each other's
  state, so retire Maintainerr before another cleanup tool goes in.
- **The route sits behind Authelia two_factor**, because the UI can set a collection to delete
  media (`k8s/services.yml` holds the `DECIDED:` marker on the entry). Maintainerr's docs name
  no login of its own.
- **`maintainerr-data` holds all of Maintainerr's state**: `maintainerr.sqlite` with the rules,
  the collections and their hold timers, and the Sonarr, Radarr and Jellyfin
  connections with their API keys. The `maintainerr-snapshot` Job snapshots the claim before
  each revision applies, because Maintainerr migrates the database on boot.
- **The pod prefers daniel-server.** Maintainerr deletes media only through the Sonarr,
  Radarr and Jellyfin APIs, so it mounts no `media-data`; its own file writes stay under `/opt/data`.

## Notable

- **The role ships no Secret.** Maintainerr reads every connection from its database, which
  its settings pages write. Enter the in-cluster URLs: `http://jellyfin:8096`,
  `http://sonarr:8989` and `http://radarr:7878`. A public hostname sends the calls into
  Authelia's forward-auth, which answers 302. Sonarr's and Radarr's NetworkPolicies admit `app: maintainerr` through `netpol_from` on their entries in
  `k8s/services.yml`. Jellyfin's `:8096` admits every source
  (`k8s/roles/netpol-baseline/builder.py:jellyfin`).
- **The pod reaches Jellyfin, Sonarr, Radarr, DNS and the internet, and no other private
  address**, through the `maintainerr-egress` policy
  (`tests/k8s/edge/test_app_egress.py::test_the_named_pods_are_dns_and_the_apps_it_dials`).
  A connection to another app, such as a request manager, needs that app in
  `k8s/roles/maintainerr/builder.py:CONNECTED_APPS`. A connection through a `.local.` name
  fails, because Traefik is not on the list.
- **Deletion off is runtime state, not repo config.** A collection's action lives in the
  database, so no template can hold it off. Bring the role up in this order:
  1. Create each rule's collection with the action *Do nothing* (`DO_NOTHING`).
  1. Check that the first rule pass collects only the titles its rules name.
  1. Wait for one hold period to end, and check what Maintainerr would have acted on.
  1. Then switch the collection to a delete or unmonitor action.
- **Sonarr runs the v5 beta, and sonarr-verify sends Maintainerr's Sonarr reads, not its
  writes.** `k8s/roles/sonarr/files/sonarr_verify.py:check_maintainerr` fails a Sonarr
  revision whose series or episode answer lacks a field Maintainerr reads. No check sends the
  writes, so after each Sonarr, Radarr or Maintainerr bump read them again before a collection deletes.
  The last source read covers Maintainerr `v3.36.0` (2026-12-30), Sonarr `v5.0.0.3041` (2026-12-24) and
  Radarr `v7.1.2.11103` (2026-12-26), and no later version of any of them. Every call
  binds to a V3 handler in those versions. The calls to Sonarr:
  - `PUT series/` and `PUT series` send the whole series with no id in the path.
    `[RestPutById]` routes `{id:int?}`, and `Series.ApplyChanges` copies `Seasons`,
    `Monitored` and `QualityProfileId`, so a season unmonitor takes effect.
  - `PUT episode/{id}` sends the whole episode, and `SetEpisodeMonitored` reads only
    `Monitored`.
  - `PUT series/editor` sends `seriesIds`, `tags` and `applyTags`, which `SaveAll` binds.
  - `DELETE series/{id}?deleteFiles=&addImportListExclusion=` and `DELETE episodefile/{id}`
    match `DeleteSeries` and `DeleteEpisodeFile`.
- **No check sends Maintainerr's writes to Radarr either.** The same source read covers them:
  - `DELETE movie/{id}?deleteFiles=&addImportExclusion=` and `DELETE moviefile/{id}` match
    `DeleteMovie` and `DeleteMovieFile`.
  - `PUT movie/{id}` sends the whole movie, and `Movie.ApplyChanges` copies `Monitored` and
    `QualityProfileId`.
  - `PUT movie/editor` sends `movieIds`, `tags` and `applyTags`, which `SaveAll` binds.
  - `POST exclusions/bulk` sends a list of `tmdbId`, `movieTitle` and `movieYear`, which
    `AddImportListExclusions` binds.
- **Two writes go to both apps.** `POST tag` sends `label`, which `Create` binds.
  `POST command` starts `SeriesSearch` or `MoviesSearch` after a quality profile change, and
  both apps ship the matching command class.
- **Maintainerr reads a title again just before it acts on it.** Since `v3.36.0` it skips a title that is
  excluded, that Jellyfin cannot return, or whose match just changed, and tries it on the next run
  (`checkWithMediaServer` in its `collection-handler.ts`).
- **A delete of a title Sonarr or Radarr does not track goes to Jellyfin.** Maintainerr then
  sends Jellyfin a delete for the item. Jellyfin mounts the library read-only
  (`k8s/roles/jellyfin/builder.py`), so it cannot remove the files.
- **A whole-show or whole-movie delete can repeat on additional Sonarr or Radarr servers.** A
  collection's `additionalArrSettingsIds` names them, and it is empty by default. The repeat
  sends the same `DELETE` with `deleteFiles=true`, and a failure there only logs a warning.
- **Its health signal is monitor-bridge's `maintainerr` row**
  (`k8s/roles/monitor-bridge/files/checks/service.py:check_maintainerr`), every 5 minutes. It
  counts `[ERROR]` and `[FATAL]` lines in Maintainerr's log in Loki, past a 10-minute startup
  grace, over the last 12 hours. `MaintainerrErrorsFound` in observability's
  `bridge-exporter.yaml` pages a down row. The grace exists because Maintainerr can boot before
  Jellyfin answers after a node reboot, and logs the failed read at ERROR. The probes read
  `/api/health/live` and `/api/health/ready`, and the ready probe also checks the database.
- **A disk-space rule needs its disk chosen.** Without one, Maintainerr adds up every entry of
  Sonarr's or Radarr's disk list. That list names daniel-box's root disk several times, so the rule
  starts far too late. No rule tests free disk. `CheckFailed` for `disk-health`, at 75% used
  (`hosts/components/k3s-host-checks/defaults/main.yml:k3s_disk_max_pct`), pages instead.
- **The root filesystem is read-only**, with an `emptyDir` at `/tmp`. Every file Maintainerr
  writes, including the UI bundle `start.sh` restages on each boot, goes under `DATA_DIR`
  (`/opt/data`).
- **`files/rule-watch-episodes.yml` records the one rule, *Watch Episodes*.** It is Maintainerr's YAML
  export, and nothing applies it: re-import it by hand after a rebuild. It matches a watched episode
  of a series without the `janitorr-keep` tag. The operator deleted the two rules that removed old
  films and shows (2026-12-31), so no rule touches a film.
- **The rule compares the last view with the date added**, because Jellyfin gives an episode its
  watched mark back when the same episode is downloaded again. Without that condition, a new copy
  would match before anybody plays it.
- ***Is Watched* is true once any Jellyfin user has watched the episode.** Maintainerr reads the
  watch history of every user (`getWatchState` in its `jellyfin-adapter.service.ts`).
- **The delete action on an episode is *Unmonitor and delete episode*.** Sonarr stops monitoring the
  episode, so it does not fetch it again. The library has no backup and no recycle bin, and the
  `janitorr-keep` tag protects only a title that carries it.
- **To protect a series**, open it in Sonarr, choose Edit, type `janitorr-keep` under Tags and
  save. Sonarr creates the tag. The rules read it at the next run. A tag that no title has disappears from the list, so its absence means that nothing is
  protected.
- **Maintainerr's schedule and log lines are in the pod's `TZ`, not UTC.** The rules run at 00:00, 08:00
  and 16:00, and the collections are handled at 00:00 and 12:00, so in winter the first deletion after the
  08:00 run comes at 18:00 UTC. The database holds the schedule.
- **`BEFORE` with a number of days means added more than that many days ago.** `AFTER` means a
  date that many days in the future, so an added-date rule that uses it matches nothing.
- **Maintainerr's YAML export of a rule carries neither a collection's action nor its hold.**
  Read both in the UI. The *Collection handler summary* log line counts the collections it skipped as *Do Nothing*, so 0
  there means no active collection is held off that way.

## Editing

- Manifests: `builder.py`. The Service and the IngressRoute come from `scripts/renderer/builders/edge.py:default_service` and `scripts/renderer/builders/edge.py:default_ingressroutes`, off the containers_list entry.
- Image pin, Renovate stance, resources, uid and the claim: `defaults/main.yml`.
- Read the health row: `uv run python scripts/diagnostics/probe.py monitors --checks maintainerr`.
