#!/usr/bin/env python3
"""mkv attachment-name repair — sweep the library and rename attachments ffmpeg 7.1 rejects.

Every new mkv arriving from any path (Sonarr, Radarr, a manual copy) can carry the same bad attachment
name, and the symptom — burned-in-subtitle transcodes returning "source error" while direct play
works — points at Jellyfin rather than at the file, so it is expensive to rediscover.

mkvpropedit rewrites the header in place without touching or re-encoding any track.

DECIDED: renaming the attachment is safe, because an ASS subtitle script references a font by its
INTERNAL family name (the `Style:` line's fontname), never by the attachment's filename.

Runs on daniel-box from homelab-mkv-attachment-repair.timer, under `uv run --no-project --python
<pin>` (host_python_version in estate/vars.yml). Reads the env file MKV_ATTACHMENT_CONFIG names
(default: config.env beside this script). Writes a {ts,ok,msg} state file, which
mkv-attachment-repair-health.sh turns into a textfile verdict.

Usage:
  mkv_attachment_repair.py                # sweep the configured root, repair, write state
  mkv_attachment_repair.py --dry-run      # report what it would rename, write no state
  mkv_attachment_repair.py --dry-run PATH # just these files
"""

import argparse
import json
import os
import pathlib
import subprocess
import sys
import time
from collections.abc import Sequence

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.append("/usr/lib/homelab")
import mkv_attachment_logic as mal
from host_lib import (
    atomic_write,
    log,
    parse_env_file,
)

CONFIG_PATH = os.environ.get(
    "MKV_ATTACHMENT_CONFIG", "/usr/lib/homelab/mkv-attachment-repair/config.env"
)
# One mkvmerge or mkvpropedit call on one file, in seconds.
TOOL_TIMEOUT_S = 120


def load_config() -> dict[str, str]:
    """Return os.environ overlaid with the env file at CONFIG_PATH, when it exists."""
    cfg = dict(os.environ)
    if os.path.exists(CONFIG_PATH):
        cfg.update(parse_env_file(CONFIG_PATH))
    return cfg


def write_state(state_file: str, ok: bool, msg: str) -> None:
    atomic_write(
        state_file, json.dumps({"ts": int(time.time()), "ok": bool(ok), "msg": msg})
    )


def attachment_names(path: pathlib.Path) -> list[str]:
    """Attachment filenames as `mkvmerge -J` reads them from the header, in header order.

    Image attachments are cover art, not fonts, and are left out.

    Raises:
        subprocess.CalledProcessError: mkvmerge exited with neither 0 nor 1, its warning code.
        ValueError: mkvmerge does not read the file as a container, or answered in another shape.
    """
    cmd = ["mkvmerge", "-J", str(path)]
    r = subprocess.run(
        cmd, capture_output=True, encoding="utf-8", timeout=TOOL_TIMEOUT_S
    )
    if r.returncode not in (0, 1):
        raise subprocess.CalledProcessError(r.returncode, cmd, r.stdout, r.stderr)
    try:
        report = json.loads(r.stdout)
        container = report["container"]
        if not (container["recognized"] and container["supported"]):
            raise ValueError("mkvmerge does not recognize the container")
        return [
            a["file_name"]
            for a in report["attachments"]
            if not a.get("content_type", "").startswith("image/")
        ]
    except (KeyError, TypeError, AttributeError) as e:
        raise ValueError("unexpected mkvmerge report: %r" % e) from e


def repair_file(path: pathlib.Path, renames: list[tuple[str, str]]) -> str | None:
    """Rewrite the header, then re-probe. Returns None on success, else the failure reason.

    The re-probe is not ceremony: mkvpropedit exits 0 on a selector that matched nothing, so its
    return code alone cannot tell a rename from a no-op.
    """
    cmd = ["mkvpropedit", str(path), *mal.mkvpropedit_args(renames)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=TOOL_TIMEOUT_S)
    if r.returncode != 0:
        return "%s: mkvpropedit rc=%d %s" % (
            path.name,
            r.returncode,
            (r.stderr or r.stdout).strip()[:200],
        )
    left = [n for n in attachment_names(path) if not mal.is_safe(n)]
    if left:
        return "%s: still unsafe after rewrite: %s" % (path.name, left)
    return None


def sweep(roots: list[pathlib.Path], apply_changes: bool) -> tuple[bool, str]:
    """(ok, msg). Walks every root, repairs what ffmpeg would reject, reports the counts."""
    files = mal.iter_targets(roots)
    scanned = 0
    repaired = 0
    failures: list[str] = []

    for f in files:
        scanned += 1
        try:
            renames = mal.plan(attachment_names(f))
        except (
            subprocess.CalledProcessError,
            subprocess.TimeoutExpired,
            OSError,
            ValueError,
        ) as e:
            failures.append("%s: probe failed: %s" % (f.name, e))
            continue
        if not renames:
            continue
        log("%s" % f)
        for old, new in renames:
            log("    %r -> %r" % (old, new))
        if not apply_changes:
            repaired += 1
            continue
        try:
            reason = repair_file(f, renames)
        except (
            subprocess.CalledProcessError,  # from the re-probe inside repair_file
            subprocess.TimeoutExpired,
            OSError,
            ValueError,
        ) as e:
            reason = "%s: rewrite failed: %s" % (f.name, e)
        if reason:
            failures.append(reason)
            log("    FAILED %s" % reason)
            continue
        repaired += 1
        log("    ok")

    return mal.verdict(scanned, repaired, failures)


def main(argv: Sequence[str] | None = None) -> int:
    """Parse args, sweep the configured (or given) paths, and write the state file.

    With `--dry-run`, sweeps and reports without renaming anything and writes no state file.
    A sweep that raises is caught and recorded as a failed run rather than propagated, so a bad
    sweep pages through the state file instead of crashing the cron. Always returns 0 — the exit
    code carries no information, the state file does.
    """
    ap = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    ap.add_argument(
        "--dry-run",
        action="store_true",
        help="report the renames without rewriting anything, and write no state file",
    )
    ap.add_argument(
        "paths",
        nargs="*",
        type=pathlib.Path,
        help="mkv files or directories to sweep; default is the configured media root",
    )
    args = ap.parse_args(argv)

    cfg = load_config()
    state_file = cfg.get(
        "MKV_ATTACHMENT_STATE_FILE",
        "/var/lib/autofix-fake-remux/mkv_attachment_state.json",
    )
    roots = args.paths or [
        pathlib.Path(cfg.get("HOST_DATA_ROOT", "/srv/media")) / "media"
    ]

    log(
        "mkv attachment repair starting (%s)" % ("dry run" if args.dry_run else "apply")
    )
    try:
        ok, msg = sweep(roots, apply_changes=not args.dry_run)
    except (
        Exception
    ) as e:  # a sweep that cannot run at all is this check's own failure -> page
        ok, msg = False, "mkv attachment repair error: %s" % e
    log(f"{'OK  ' if ok else 'DOWN'} {msg}")
    if not args.dry_run:
        write_state(state_file, ok, msg)
    # Return 0 even on a DOWN verdict: the state file is the signal.
    return 0


if __name__ == "__main__":
    sys.exit(main())
