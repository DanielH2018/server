# configarr record — the Anime local custom formats and the cutoff

Working-out moved off `k8s/roles/configarr/CLAUDE.md`, which a session reads on every touch of
the role. The role doc keeps the rules. This page keeps the table of five local custom formats
(CFs) that Configarr adds to the hand-made ones in Sonarr's `Anime` profile, and why
`cutoffFormatScore` stays at 400. Since 2026-12-17 the profile takes TRaSH's `anime` size preset, not `series`.

## The five local custom formats

| Local CF | Match | Score in Anime | Effect |
|---|---|---|---|
| `Fake/Mislabeled Remux Groups` | release group `^(NTRX)$` | **-10000** | rejected (profile `minFormatScore=0`); Sonarr's `WEB-1080p` and Radarr's `HD Bluray + WEB` score it -10000 too |
| `Raw TV Recordings` | release title with a broadcast channel or `MPEG2` beside `WIDTHxHEIGHT`, and no subtitle tag | **-10000** | rejects the release; Sonarr's `WEB-1080p` scores it -10000 too |
| `Trusted Anime Groups` | `^(TTGA)$`, `^(LostYears)$` | **+200** | preferred on upgrade |
| `Anime English-Sub Groups` | `^(SubsPlease\|Erai-raws\|ASW\|EMBER\|ToonsHub)$` | **+300** | prefer releases that ship English soft subtitles |
| `Anime Multi-Sub / Dual-Audio (title)` | release title `Multi-Sub`/`Dual-Audio` | **+100** | milder English-sub preference by title tag |

## Why `cutoffFormatScore` is 400

**`cutoffFormatScore` is 400 (2026-07-17), and configarr pins it as the Anime entry's
`upgrade.until_score` in `k8s/roles/configarr/templates/config/config.yml.j2`.** A grab from
an unlisted group misses the +300/+100 English-sub bonus, so it scores in the low hundreds,
stays under the cutoff and keeps upgrading until Sonarr finds a listed release. **Only the +300
`Anime English-Sub Groups` path is guaranteed to clear 400** — a listed-group sub lands ≥400,
and a release that trips only the milder +100 title CF scores ~105 and stays *permanently*
upgrade-eligible. That is intended: the cutoff stays 400 so such an episode keeps searching.
The accepted cost (2026-07-18 review) is ongoing RSS/search churn for it plus a hard delete
on each upgrade — Sonarr's recycle bin is off, so an upgrade has no undo.

## The hand-made formats

The operator's `Anime Profile N_N_N` formats and their scores are the
`configarr_k8s_anime_formats` table in `k8s/roles/configarr/defaults/main.yml`, and Configarr
writes them to Sonarr. A Sonarr built from nothing gets the whole scheme on its first sync.
`k8s/roles/configarr/files/baseline/anime-profile.json` is a snapshot of the live profile, and a
test holds the sync config's qualities, cutoff and scores to it.
