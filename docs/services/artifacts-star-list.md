# Starred Artifacts

A star keeps an artifact from being pruned. The artifacts browser puts a star on each card, and each
served HTML artifact shows the same star as a button at its top right. The "starred only" checkbox
filters the list to starred ones. This page says how one click reaches the prune on every host.
`k8s/roles/artifacts/CLAUDE.md` holds the rules for editing the role.

The server adds the button's `<script>` tag as it serves a page, only when a star list is
configured, and never changes the file on disk. The script draws nothing until `GET /api/star`
answers, so a copy saved from the browser and opened elsewhere shows no button.

## One file holds every star

The server writes the list to `artifacts_stars_name` in `artifacts_stars_dir`
(`/var/lib/artifact-stars/stars.txt` on daniel-box). Each line is `<host>/<relpath>`. `<host>` is the
`/srv/artifacts/<host>` part of the artifact's URL, and it equals the `CLAUDE_ARTIFACTS_HOST` label
that the host's prune runs under. The prune is the dotfiles' `prune-artifacts.sh`. It runs at
session start, deletes only from that host's own tree and skips every artifact whose line carries
its label.

- **The list is the pod's only writable mount.** The artifact trees stay read-only. The mount is the
  directory, not the file. The server replaces the list by renaming a temp file over it, and a
  rename onto a single-file bind mount fails with EBUSY. The rename also means a prune never reads a
  half-written list, which would drop stars for that sweep.
- **The list lives outside `/home/ubuntu`.** The agent user `claude` reads the same file when it
  prunes, and it cannot traverse `/home/ubuntu` (`0750`). `k8s_host_files` creates the directory
  `0755`, and the server writes the file `0644`. It holds file names, not secrets.
- **The dotfiles name the same path.** `settings.base.json` there sets daniel-box's
  `CLAUDE_ARTIFACT_STARS_FILE` to it, so moving the file means changing both repos.

## A peer learns its stars from the sync

daniel-server prunes its own tree, so it needs its own copy of the list. The sync timer on
daniel-box, which the `claude-code` host component (`hosts/components/claude-code/`) installs, pulls
each peer's artifacts and then pushes the list to the peer's `stars_path`. The push uses the same
ssh connection as the pull, and a failed push counts toward the same failure streak. A missing list
means nothing was ever starred, and the sync pushes nothing.

A star set while the peer is unreachable reaches it on the next successful run. Until then, a
session that starts on that peer can delete an artifact that was already more than 30 days old when
you starred it. While the peer is up, the window is at most one sync interval.

## The loopback server cannot set a star on a k3s node

Every host also runs the dotfiles' loopback artifact server, `serve-artifacts.sh`. On a k3s node the
links point at this service instead, and the loopback server is only a fallback. There it shows
stars but cannot set them, because the next sync would overwrite what it wrote on daniel-server. A
workstation has no sync, so its loopback server owns its own list and sets stars itself.

## Files under `pinned/` are a separate mechanism

The prune exempts `pinned/` by path. The browser does not show those files as starred, because
removing a star from one could not let the prune delete it.
