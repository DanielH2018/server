# `hosts/components/mkv-attachment-repair` — the mkv font-attachment repair on `daniel-box`

A host timer that repairs the mkv font-attachment names that break burned-in subtitles, and the
heartbeat that reports it. `homelab-daniel-box` ships both.

## Autonomous-role contract (it rewrites media file headers with no human in the loop)

- **Scope / exclusions:** `files/mkv_attachment_repair.py`, every
  `mkv_attachment_repair_cron_minute`, rewrites an mkv header in place with `mkvpropedit` to
  rename a font attachment jellyfin-ffmpeg refuses. Header only, never a stream, and it never
  deletes a file. ASS scripts reference fonts by family name, not by attachment filename.
- **Mode (explicit + reversible):** the timer's enable link arms it. `--dry-run` reports the
  renames and changes nothing. Dropping the component from `hosts/daniel-box/package.yml` stops
  the timer on the install that drops it.
- **Authoritative sources:** the host's `ffprobe` on the file itself, under
  `media_volume_host_path`. A rename counts only when a second `ffprobe` reads the new name back.
- **Abort valves:** each `ffprobe` or `mkvpropedit` call has a time limit
  (`hosts/components/mkv-attachment-repair/files/mkv_attachment_repair.py:TOOL_TIMEOUT_S`), and a
  file that fails is reported and skipped. A sweep that finds no mkv file at all is a failure,
  because an unmounted media root otherwise reads as a clean library
  (`hosts/components/mkv-attachment-repair/files/mkv_attachment_logic.py:verdict`).
- **Required evidence:** each repaired file is posted to Discord. A post the host could not
  deliver waits in `/var/lib/autofix-fake-remux/discord-spool/` and goes out, marked as delayed,
  at the end of the next run, so within 15 minutes of the network returning.
  `mkv-attachment-repair-health`, every `mkv_attachment_repair_health_cron_minute`, writes the
  state file's verdict to node_exporter's textfile directory, and the `MkvAttachmentRepair*`
  rules in `k8s/roles/observability/files/rules/other-setup-checks.yaml` read it. The maximum
  age follows the repair's own schedule (`mkv_attachment_repair_max_age_hours`): a grace shorter
  than the gap flaps, and one much longer hides a stopped repair.
- **Next-run review:** before widening scope, such as a second library root, read the
  `mkv-attachment-repair` journal tag and the Discord posts for what the previous runs renamed.

## Notable

- **The config and state paths keep the name `autofix-fake-remux`.** A renamed state directory
  holds no state file until the next repair, and `MkvAttachmentRepairFailed` fires on the first
  such verdict. The directory also holds queued Discord posts, and the ledger and outcomes of the
  retired fake-remux jobs, which the operator keeps. The config stays beside it under the same
  name.
- **The config is a link into `/run/homelab-secrets`.** A host whose package lacks the
  webhook's secret leaves the link dangling. The unit's `AssertPathExists=` then fails the start, and the heartbeat
  reports the state file aging.
- **To check files by hand, run the installed script with `--dry-run` and a path:**
  `/usr/lib/homelab/mkv-attachment-repair/mkv_attachment_repair.py --dry-run <file or directory>`.
- Tests: `uv run pytest hosts/components/mkv-attachment-repair/tests`.
