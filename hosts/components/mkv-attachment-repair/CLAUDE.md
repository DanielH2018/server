# `hosts/components/mkv-attachment-repair` — the mkv font-attachment repair on `daniel-box`

A host timer that repairs the mkv font-attachment names that break burned-in subtitles, and the
heartbeat that reports it. `homelab-daniel-box` ships both, with both timers paused: the
package enables neither, lists no check and removes the last verdict file. The scripts stay
installed, so a `--dry-run` still names the files the repair would rewrite.

## Autonomous-role contract (it rewrites media file headers with no human in the loop)

- **Scope / exclusions:** `files/mkv_attachment_repair.py`, every
  `mkv_attachment_repair_cron_minute`, rewrites an mkv header in place with `mkvpropedit` to
  rename a font attachment jellyfin-ffmpeg refuses. Header only, never a stream, and it never
  deletes a file. ASS scripts reference fonts by family name, not by attachment filename.
- **Mode (explicit + reversible):** the timer's enable link arms it, and `when: "false"` in
  component.yml holds the link off. `--dry-run` reports the renames and changes nothing. Dropping the component from `hosts/daniel-box/package.yml` stops
  the timer on the install that drops it.
- **Authoritative sources:** the host's `mkvmerge -J` on the file itself, under
  `media_volume_host_path`. A rename counts only when a second `mkvmerge -J` reads the new name
  back. `mkvmerge` reads the container's structure and starts no video decoder, so keep
  `ffprobe` out of this job. Image attachments are left as they are.
- **Abort valves:** each `mkvmerge` or `mkvpropedit` call has a time limit
  (`hosts/components/mkv-attachment-repair/files/mkv_attachment_repair.py:TOOL_TIMEOUT_S`), and a
  file that fails is reported and skipped. A file that `mkvmerge` does not recognize as a
  container counts as failed
  (`hosts/components/mkv-attachment-repair/tests/test_mkv_attachment_repair.py::test_a_file_mkvmerge_does_not_recognize_fails_and_the_sweep_goes_on`). A sweep that finds no mkv file at all is a failure,
  because an unmounted media root otherwise reads as a clean library
  (`hosts/components/mkv-attachment-repair/files/mkv_attachment_logic.py:verdict`).
- **Required evidence:** the `mkv-attachment-repair` journal tag names each repaired file, and the
  sweep's closing line has the counts.
  `mkv-attachment-repair-health`, every 10 minutes, writes the
  state file's verdict to node_exporter's textfile directory, and `CheckFailed`
  and `CheckNotReporting` read it. The maximum
  age follows the repair's own schedule (`mkv_attachment_repair_max_age_hours`): a grace shorter
  than the gap flaps, and one much longer hides a stopped repair.
- **Next-run review:** before widening scope, such as a second library root, read the
  `mkv-attachment-repair` journal tag for what the previous runs renamed.

## Notable

- **The state directory keeps the name `autofix-fake-remux`.** A renamed state directory
  holds no state file until the next repair, and `CheckFailed` fires on the first
  such verdict. The directory also holds the ledger and outcomes of the
  retired fake-remux jobs, which the operator keeps.
- **To check files by hand, run the installed script with `--dry-run` and a path:**
  `/usr/lib/homelab/mkv-attachment-repair/mkv_attachment_repair.py --dry-run <file or directory>`.
- Tests: `uv run pytest hosts/components/mkv-attachment-repair/tests`.
