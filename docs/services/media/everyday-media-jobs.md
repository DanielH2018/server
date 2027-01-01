# Everyday Media Jobs

What to do in Sonarr (shows), Radarr (films) and Lidarr (music) when something is stuck, missing or
about to be deleted. The Grafana board *Media Downloads* shows every download at once.

| App | Address |
|---|---|
| Sonarr | <span class="fqdn" data-host="sonarr">sonarr.&lt;domain&gt;</span> |
| Radarr | <span class="fqdn" data-host="radarr">radarr.&lt;domain&gt;</span> |
| Lidarr | <span class="fqdn" data-host="lidarr">lidarr.&lt;domain&gt;</span> |

## A download is stuck

When something in an app's queue is stuck for a day, Discord gets one warning that names the app.
Nothing repairs it by itself. Open the app's **Activity → Queue** and read the message on the row.

- **The torrent no longer downloads.** To try another copy, remove the row and tick *Blocklist
  release*.
- **The app refused the import.** To take the files anyway, use the row's manual import. To try
  another copy, remove the row and tick *Blocklist release*.

## A film, an episode or an album is missing

Open **Wanted → Missing** in the app, and press the search icon on the row. Lidarr searches the
torrent sites once, when you add the album. Soulseek is searched again and again. An album that
neither finds stays missing until you search for it by hand.

## A file is gone

Open the title in the app and read its **History**, which names what deleted the file. Films, shows
and music have no backup and no recycle bin, so the way back is a new search. Sonarr stops watching
an episode whose file was deleted: turn on the bookmark icon of the episode first.

## Keep a title from being deleted

Maintainerr has one rule, *Watch Episodes*, which matches only episodes somebody has watched. To keep
a series, add the tag `janitorr-keep` to it in Sonarr. No rule matches a film or music.

## Subtitles

Subtitles come inside the downloaded release. When a release has none, search for another one.
