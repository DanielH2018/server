# Anime profile baseline snapshot

Read-only snapshot of Sonarr's **"Anime"** quality profile, captured 2026-07-16 when the
`configarr` role was introduced. Configarr does not read these files. The profile's
`quality_profiles` entry in `templates/config/config.yml.j2` restates its qualities, cutoff and
upgrade settings, and `tests/test_configarr_gate.py::test_the_anime_entry_restates_the_baseline_profile`
holds that entry to `anime-profile.json`. The bespoke custom-format scores live only in
Sonarr's DB (on its Longhorn PVC, backed up to B2); these files are their git record.

- `anime-profile.json` — the full profile as returned by `GET /api/v3/qualityprofile`
  (allowed qualities, `minFormatScore`/`cutoff`, and every custom-format score).
- `anime-cf-scores.json` — just the 52 non-zero custom-format scores, high→low. This is the
  bespoke `Anime Profile N_N_N` tier scheme that selects releases.

Refresh with the command in the role `CLAUDE.md`. The only scores Configarr enforces are the
four local CFs in `templates/config/config.yml.j2`; the role `CLAUDE.md` lists them.
