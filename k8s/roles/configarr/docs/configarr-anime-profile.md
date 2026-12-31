# Configarr Anime Profile

Configarr writes Sonarr's `Anime` quality profile. It scores releases with custom formats (CFs):
the operator's own hand-made ones, plus five local ones listed below. Sonarr stops upgrading an
episode within one quality once its score reaches 300. A higher quality, up to the
`Bluray-1080p Remux` cutoff, still replaces it. The profile takes TRaSH's `anime` size preset.
`k8s/roles/configarr/CLAUDE.md` holds the rules for editing the role.

## The five local custom formats

| Local CF | Match | Score in Anime | Effect |
|---|---|---|---|
| `Fake/Mislabeled Remux Groups` | release group `^(NTRX)$` | **-10000** | rejected (profile `minFormatScore=0`); Sonarr's `WEB-1080p` and Radarr's `HD Bluray + WEB` score it -10000 too |
| `Raw TV Recordings` | release title with a broadcast channel or `MPEG2` beside `WIDTHxHEIGHT`, and no subtitle tag | **-10000** | rejects the release; Sonarr's `WEB-1080p` scores it -10000 too |
| `Trusted Anime Groups` | release group in `configarr_k8s_anime_trusted_groups` | **+4000** | preferred on upgrade |
| `Anime English-Sub Groups` | `^(SubsPlease\|Erai-raws\|ASW\|EMBER\|ToonsHub\|VARYG)$` | **+300** | prefer releases that ship English soft subtitles |
| `Anime Multi-Sub / Dual-Audio (title)` | release title `Multi-Sub`/`Dual-Audio` | **+100** | milder English-sub preference by title tag |

## Why `cutoffFormatScore` is 300

Configarr sets it as the Anime entry's `upgrade.until_score` in
`k8s/roles/configarr/templates/config/config.yml.j2`.

**The +300 `Anime English-Sub Groups` format reaches 300 by itself**, so Sonarr keeps the first
copy from one of those groups. It does not fetch a second one that scores higher. A release that
matches only the +100 title format scores about 105 and stays upgrade-eligible.

`Bluray-1080p` shares a quality group with the 1080p web qualities. A later `Bluray-1080p`
release therefore does not replace a web copy that scores 300 or more.

## The hand-made formats

The operator's `Anime Profile N_N_N` formats and their scores are the
`configarr_k8s_anime_formats` table in `k8s/roles/configarr/defaults/main.yml`, and Configarr
writes them to Sonarr. A Sonarr built from nothing gets the whole scheme on its first sync.

**A trusted group is matched on the release group, never on the title.** A title pattern for the
group AC also matched the sound format `E-AC-3`. That gave a French-subtitled copy 4000 points on
2026-12-12. Rows for groups this library never met went with it (operator, 2026-12-31).

## Why it works this way

- **2026-07-18.** A review accepted the cost: an episode below the cutoff keeps searching, and
  each upgrade deletes the old file. Sonarr's recycle bin is off, so an upgrade has no undo.
- **2026-12-17.** The operator chose the `anime` size preset over `series`.
