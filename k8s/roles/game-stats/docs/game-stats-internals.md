# Game Stats

The `valheim-stats` exporter counts each Valheim player's playtime and deaths. It reads the
server's console lines from Loki, keeps the totals in SQLite and shows them to Prometheus. It runs
only while the Valheim server does. This page explains how it reads the console.
`k8s/roles/game-stats/CLAUDE.md` holds the rules for editing the role.

## Check the numbers

The dashboard shows two metrics that expose a mismatch:

- **`valheim_stats_unmatched_player_lines_total`** counts lines that look like a player event but
  do not parse. Expect a flat zero. A rise while the player metrics freeze means upstream changed
  the wording.
- **`valheim_connections` and `valheim_players_online`** are the server's own count, about every
  10 minutes, and the count from tracked sessions. The second is capped at the first. If it reads
  lower, a spawn line was missed or reworded.

A start reads at most 28 days of Loki (`BACKFILL_DAYS=28`), because Loki refuses a query longer
than 721 hours. After a longer stop, the exporter skips the older lines.

## The console lines

```text
Got handshake from client 76561198108936133       <- connect
Got character ZDOID from Testvazz : 954855457:113  <- spawn (ALSO fires on respawn)
Got character ZDOID from Testvazz : 0:0            <- death
Closing socket 76561198108936133                   <- disconnect
Game - OnApplicationQuit                           <- shutdown
ZNet.LoadWorld: Midgard (Midgard), save number 1750 <- start
 Connections 0 ZDOS:919563  sent:0 recv:0          <- heartbeat, every ~10 min
```

A death is a character line with the id `0:0`.

## Sessions that miss a disconnect

A shutdown, a start, or a heartbeat with 0 connections closes every open session. The heartbeat
recovers a session whose `Closing socket` line was missed.

A heartbeat above 0 but below the number of open sessions closes nothing. The count does not say
which session is stale, and a wrong guess would credit a live player's hours to the stale one.
Until the next heartbeat settles it, the exporter caps `valheim_players_online` at the server's
count. It also stops each open session's playtime at that player's last evidence, never below what
the counter already showed.

A session closed this way ends at the later of the player's last event and the last heartbeat
that covered every open session. Another player never extends it. That time is saved as the
player's `last_seen`, so a restart of the exporter keeps the hours.

After the exporter starts, a loaded session's playtime stays at that player's last evidence until
the exporter reads a line logged since it started. A server that lost power logs no shutdown, so
the time it was off would otherwise show as playtime until the world loads.

Heartbeats feed the gauge but stay out of the SQLite event table, where they would outnumber the
events.

## Three traps in the parser

- **Search the patterns, never anchor them at `^`.** The image puts its own supervisord prefix on
  every line (`Aug 13 16:53:42 supervisord: valheim-server …`). `test_valheim_stats.py` runs every
  case through the prefix.
- **A spawn during an open session means the player came back after a death**, not a new
  session. Otherwise every death adds a session.
- **A disconnect names only the SteamID.** The exporter maps it to a name by pairing a handshake
  with the next spawn. Two players who connect at once can be crossed, which puts that session's
  playtime on the wrong player for good. Deaths use the name directly, so trust them more.

## How `stats_lib.py` reaches the pod

The exporter runs in a plain `python` pod. A script run directly imports only from its own
directory, so a ConfigMap holds `stats_lib.py` beside the entry script.
`k8s/roles/game-stats/builder.py:configmap` writes it with `role_scripts`, which never renders the
files through Jinja.

A script edit changes the ConfigMap, so the pod's `checksum/restart` annotation changes and it rolls.
`scripts/renderer/tests/manifests/test_renderer_game_stats_restart.py` checks that the ConfigMap
holds both files and the pod runs the script from the mount.
`scripts/renderer/tests/manifests/test_renderer_restart_properties.py` checks the restart.

## Why it works this way

- **2026-09.** The restart pattern searched for a line this server never logs, so a missed
  disconnect left two players online for three weeks. The server logs `ZNet.LoadWorld:`.
- **2026-09-26.** Real play had confirmed the line formats, which came from other projects: 375
  deaths and no unmatched lines.
