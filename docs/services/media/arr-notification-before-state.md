# arr-notification record — the rows the seed Job adopted

Working-out moved off `k8s/roles/arr-notification/CLAUDE.md`, which a session reads on every
touch of the role. The role doc keeps the rules. This page keeps the before-state the seed Job
adopted, measured on 2026-09-06, and what each app carried when the Job first ran.

## The before-state it adopts (measured 2026-09-06)

**HISTORY —** Both apps already carried a Discord notification named `Discord (health)`, created by hand:

| app | id | name | implementation | triggers true |
|---|---|---|---|---|
| sonarr | 3 | `Discord (health)` | Discord | `onHealthIssue`, `onHealthRestored` |
| radarr | 1 | `Discord (health)` | Discord | `onHealthIssue`, `onHealthRestored` |

**HISTORY —** Both point at the same webhook, and that webhook is byte-for-byte the SOPS
`arr_discord_webhook_url` that `autofix-bridge` and the `fake-remux` component already read. So this role
adopted two rows and minted nothing: the first deploy reported **no change**.

**HISTORY —** Lidarr (added in #8365) had no such row. Its first deploy was to **create**
`Discord (health)` from `GET /api/v1/notification/schema`, with the same health-only triggers.
On 2026-11-14 Lidarr's seed Job reported **no change**, so the row exists.

**HISTORY —** prowlarr carried a hand-made `Discord (health)` row whose webhook Discord
answered with a 404 on 2026-11-21, while the SOPS webhook still passed monitor-bridge's
`discord` check (#9565). Its seed Job adopts that row by name and writes the SOPS webhook
into it.

**HISTORY —** sonarr carried an `Episode Trimmer` CustomScript notification (id 2,
`onDownload` + `onUpgrade`) that ran `/config/sonarr-episode-trimmer.py`, a file the pod never
had. The operator deleted the row in the UI on 2026-11-22 (#9737).

## The create path before Lidarr's first deploy

**HISTORY — The create path is unexercised live until Lidarr's first deploy.** The sonarr and radarr
notifications already existed when this role was written, so only the update-and-no-op branch
has run against those apps. Lidarr's first deploy is the first live create; before it, the
create branch is covered by the schema test and the fixture run alone.
