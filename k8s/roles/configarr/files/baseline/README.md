# Anime profile baseline snapshot

`anime-profile.json` is Sonarr's **"Anime"** quality profile as `GET /api/v3/qualityprofile`
returns it: the allowed qualities, the cutoff, `minFormatScore` and every custom-format score.
Configarr does not read it.
`tests/test_configarr_gate.py::test_the_anime_entry_restates_the_baseline_profile` holds the
profile's entry and scores in the sync config to it.

Refresh it with the command in the role `CLAUDE.md`.
