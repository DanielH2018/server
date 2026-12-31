# Valheim

1. To start the server, open the Deploy page (<span class="fqdn" data-host="deploy.local">deploy.local.&lt;domain&gt;</span>), *Game servers*, and press
   *Start*.
1. Wait until it reads `running`. After a long pause the server updates itself first, which can take
   15 minutes.
1. In the game, join `valheim.<domain>` on port 2456. The password is the secret `valheim_server_pass`.
1. Press *Stop* when you are done.

The Valheim server runs with BepInEx mods. The plugins are built into a small image of their own,
and an init container copies them into the server at each start. A Ready pod proves nothing about
mods, so read the boot log. `k8s/roles/valheim/CLAUDE.md` holds the rules for editing the role.

## The mods

The list comes from `valheim_k8s_mods` in `k8s/roles/valheim/defaults/main.yml`. The image
installs BepInExPack itself.

--8<-- "assets/generated/fragments/valheim-mods.md"

- **Players need the same versions locally.** Every mod here runs on the client too, and a mod
  that uses ServerSync can refuse a client with a different version.
- **The game can update under the mods.** The image's `UPDATE_CRON` default checks every 15
  minutes. A Valheim release can break a mod with no repo change and no failing check. Set
  `UPDATE_CRON: ""` in the deployment to make updates deliberate.

## Adding or debugging a mod

1. Check the candidate's assembly for a `ZRoutedRpc.Everybody` reference, a field Valheim
   `l-1.0.7` removed. A clean result is necessary, not sufficient.
1. Enable one mod at a time and read the boot log before the next.

Three things in the log look like success and are not:

- **A ServerSync version line.** `Sending AzuCraftyBoxes version 1.8.15 ... to the client` prints
  even for a plugin that has already thrown. A load error belongs to the plugin named above it,
  between two `Loading [...]` lines.
- **A clean join on the server.** A player can connect and then be unable to move. The sign is
  **no `Got character ZDOID` line** for that peer.
- **A plugin that says it installed.** Look for a `MissingMethodException` after the
  `Loading [...]` lines. One mod logged "installed" and then threw every frame.

## How the plugins get in

`templates/Dockerfile.j2` downloads each Thunderstore release, checks its sha256 and takes out the
DLL. The `mods` initContainer copies the DLLs. A download at boot would let a Thunderstore outage
start the server without mods, with the pod Ready. The image is named `valheim` and contains no
server.

The initContainer writes two directories, and both are needed:

- `/config/bepinex/plugins/homelab`, which a BepInEx or Valheim update rebuilds the install from.
- `/opt/valheim/bepinex/BepInEx/plugins/homelab`, which the server loads. The image refreshes it
  only during such an update, so a mod bump alone would keep the old DLLs.

It wipes each `homelab/` directory before it copies, so a dropped mod disappears. Mod `.cfg` files
sit in `/config/bepinex`, on the backed-up claim.

The deployment sets no `PRE_BEPINEX_CONFIG_HOOK`, because the image creates the `plugins`
directory itself. A hook can use only variables the pinned image still defines, so read its
`common` script at that tag before you add one.

## Boot and startup traps

- **The probes read `/proc/net/udp` and `/proc/net/udp6`.** Valheim is UDP, so a TCP-table probe
  never passes. The server binds IPv6, so `/proc/net/udp` alone never matches. `:0998` is port
  2456 in hex. A connect probe would log a join attempt each time.
- **Keep `SETGID`.** The image's cron runs the hourly world backup and the update check, and cron
  needs `SETGID` for every job. Without it every run fails while the rest of the log looks
  healthy.
- **`SYS_NICE` stops a Steam warning on every boot.**
- **No `DAC_OVERRIDE` is needed**, because the server runs as root and owns its files. Add it only
  if a world save fails.
- **The first start is slow.** SteamCMD downloads about 1.8 GB into an empty install claim.
  `ROLLOUT_TIMEOUT` in the role's `builder.py` and `failureThreshold: 60` on the startup probe
  allow for it. Flux's `timeout` and `progressDeadlineSeconds` both read that constant. Later
  boots take under a minute before the world loads.

## Ports left unpublished

- **9001 (supervisord)** controls processes in the container with no authentication. Leave
  `SUPERVISOR_HTTP` off.
- **2458** is for crossplay and binds only with `CROSSPLAY=true`. The image's README warns that
  mods using RPC may want it. If a mod's sync misbehaves, try this port and a router forward
  first.

## Why it works this way

- **2026-09-02.** The image's hourly world zips sat on the backed-up claim, so every weekly backup
  uploaded them again and B2 hit its storage alert. They go to `/opt/valheim/backups` on the claim
  with no backup, and the image deletes them after 3 days.
- **2026-09 to 2026-10.** Valheim 1.0 updates broke most of the mods tried. The ten that failed
  are out of the file. Read
  [the removal](https://github.com/DanielH2018/server/pull/5776), with each version, sha256 and
  boot error, before you add one back.
