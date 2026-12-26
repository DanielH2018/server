# Configarr Anime Profile

Configarr writes Sonarr's `Anime` quality profile. It scores releases with custom formats (CFs):
the operator's own hand-made ones, plus five local ones listed below. Sonarr keeps upgrading an
episode until its score reaches 400. The profile takes TRaSH's `anime` size preset.
`k8s/roles/configarr/CLAUDE.md` holds the rules for editing the role.

## The five local custom formats

| Local CF | Match | Score in Anime | Effect |
|---|---|---|---|
| `Fake/Mislabeled Remux Groups` | release group `^(NTRX)$` | **-10000** | rejected (profile `minFormatScore=0`); Sonarr's `WEB-1080p` and Radarr's `HD Bluray + WEB` score it -10000 too |
| `Raw TV Recordings` | release title with a broadcast channel or `MPEG2` beside `WIDTHxHEIGHT`, and no subtitle tag | **-10000** | rejects the release; Sonarr's `WEB-1080p` scores it -10000 too |
| `Trusted Anime Groups` | `^(TTGA)$`, `^(LostYears)$` | **+200** | preferred on upgrade |
| `Anime English-Sub Groups` | `^(SubsPlease\|Erai-raws\|ASW\|EMBER\|ToonsHub)$` | **+300** | prefer releases that ship English soft subtitles |
| `Anime Multi-Sub / Dual-Audio (title)` | release title `Multi-Sub`/`Dual-Audio` | **+100** | milder English-sub preference by title tag |

## Why `cutoffFormatScore` is 400

Configarr sets it as the Anime entry's `upgrade.until_score` in
`k8s/roles/configarr/templates/config/config.yml.j2`.

A release from an unlisted group gets no English-sub bonus, so it scores in the low hundreds.
Sonarr keeps upgrading it until it finds a listed release. **Only the +300
`Anime English-Sub Groups` format is certain to clear 400.** A release that matches only the +100
title format scores about 105 and stays upgrade-eligible for good.

## The hand-made formats

The operator's `Anime Profile N_N_N` formats and their scores are the
`configarr_k8s_anime_formats` table in `k8s/roles/configarr/defaults/main.yml`, and Configarr
writes them to Sonarr. A Sonarr built from nothing gets the whole scheme on its first sync.
`k8s/roles/configarr/files/baseline/anime-profile.json` is a snapshot of the live profile, and a
test holds the sync config's qualities, cutoff and scores to it.

## Why it works this way

- **2026-07-18.** A review accepted the cost: an episode below the cutoff keeps searching, and
  each upgrade deletes the old file. Sonarr's recycle bin is off, so an upgrade has no undo.
- **2026-12-17.** The operator chose the `anime` size preset over `series`.
