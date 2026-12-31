#!/usr/bin/env python3
"""Extend the Object Lock retention of every Longhorn object in the B2 weekly bucket.

WHY THIS EXISTS. The bucket has Object Lock enabled with no default retention, because a
default retention makes B2 demand a Content-MD5 header on every upload and Longhorn's S3 client
sends none (ADR-0041). Nothing locks a version at upload, so this sweep sets each current
object's governance retention to now plus `RETENTION_DAYS`, once a day. A new block is locked
by the next run, and a base block that every retained weekly backup still references stays
locked however old its upload is.

WHY NOT FULL BACKUPS. Longhorn's `full-backup-interval` re-uploads every block, which renews
its lock too, but the re-upload is a new version of a content-addressed name. The version it
replaces stays billed until the lifecycle rule removes it, so the bucket would carry about two
copies of the referenced set against B2's 10 GB free tier.

WHY A PRUNE STILL WORKS. Longhorn deletes with a version-less `DeleteObject`, which writes a
hide marker that B2 allows over a locked version. A pruned object drops out of the next
listing, so the sweep stops extending it and its lock lapses within one period.

WHAT IT COSTS. One authorize, one `b2_list_buckets` and one `b2_list_file_names` page per 1,000
objects, all Class C: about four a day. Each `b2_update_file_retention` is Class A, which B2
does not meter.

WHAT IT TRIES AGAIN. B2 answers a few updates in a thousand with a fault of its own. The sweep
sends those again after each wait in `RETRY_WAITS_S`, and only what the last pass left is a failure.

EXIT CODES. 0 after a sweep, 1 when B2 refused an update, when nothing could be locked, or when
the bucket or the key departs from ADR-0041, 75 when the credentials,
the authorize, the bucket read or the listing failed, or an update got no answer from B2. A run
stops at the first unanswered call rather than wait out the timeout on every object. The timer's
unit reads the code: only 0 writes the `b2-retention` check's verdict, and any other code runs the
sweep once more and then posts to Discord.

WHEN IT IS BLOCKED. It changes nothing, prints a `blocked:` line and exits 1 while the bucket's
lock is off or unreadable, while the key lacks `writeFileRetentions`, or when the backup folder
holds no object. Every run fails until each is put right.

WHAT ELSE FAILS A RUN. A bucket default retention makes B2 refuse every Longhorn upload, and a
key that holds `bypassGovernance` is not bound by the locks. The sweep still locks every object,
because the period is its own, then names the fault and exits 1.

Usage (the homelab-b2-retention timer runs it from the primary checkout):
    uv run python scripts/backup/b2_extend_retention.py
"""

import sys
import time
from collections.abc import Callable
from datetime import datetime, timezone

from diagnostics.probe_lib import core
from lib import estate, observability
from lib.b2 import B2Error, B2Session, BucketLock
from lib.cli_help import ArgumentParser
from lib.exit_codes import FAILED, OK, TEMP_FAIL
from lib.repo_paths import K8S_ROLES

# The folder of the backup target's URL, as the longhorn-backup builder writes it.
BACKUPSTORE_PREFIX = "{k3s_longhorn_backup_prefix}/backupstore/volumes/".format_map(
    estate.role_defaults(K8S_ROLES / "longhorn-backup")
)
# A backup's lock file lives seconds; locking its version only keeps a hidden marker billed.
LOCKS_SEGMENT = "/locks/"
CAPABILITY = "writeFileRetentions"
BYPASS_CAPABILITY = "bypassGovernance"
# Shorter than the weekly prune age, so a pruned block's hidden version stays billed at most this long.
RETENTION_DAYS = 7
# B2's error code for a version that a prune removed between the listing and the update.
FILE_NOT_PRESENT = "file_not_present"
# B2's error codes for a fault of its own, which the same call later does not meet.
RETRY_CODES = frozenset({"internal_error", "service_unavailable", "too_many_requests"})
RETRY_WAITS_S = (30, 120)
TAG = "b2-retention"


def lock_problem(lock: BucketLock) -> str:
    """Why the bucket cannot take a per-object retention, or ""."""
    if not lock.readable:
        return "the key cannot read the bucket's Object Lock setting"
    if not lock.enabled:
        return "Object Lock is off on the bucket"
    return ""


def setting_faults(lock: BucketLock, capabilities: list[str]) -> list[str]:
    """What departs from ADR-0041 without stopping the sweep."""
    faults = []
    if lock.default_retention:
        faults.append(
            f"the bucket has a {lock.default_retention} default retention, so B2 refuses "
            "every Longhorn upload"
        )
    if BYPASS_CAPABILITY in capabilities:
        faults.append(f"the key holds {BYPASS_CAPABILITY}, so no lock binds it")
    return faults


def lockable(files: list[dict]) -> list[dict]:
    """The listed objects whose retention the sweep extends: all but backup lock files."""
    return [f for f in files if LOCKS_SEGMENT not in f.get("fileName", "")]


def extend(
    session: B2Session,
    files: list[dict],
    until_ms: int,
    sleep: Callable[[float], None],
) -> tuple[int, int, list[str]]:
    """Set each file's governance retention to `until_ms`, trying B2's own faults again.

    Returns:
        (extended, gone, failures): the count updated, the count a prune removed after the
        listing, and one `name: error` line per file that the last pass left refused.

    Raises:
        B2Error: a call that B2 never answered, which ends the sweep.
    """
    extended = gone = 0
    failures = []
    for wait_s in (*RETRY_WAITS_S, None):
        again = []
        for f in files:
            try:
                session.set_retention(
                    f["fileName"], f["fileId"], "governance", until_ms
                )
            except B2Error as exc:
                # No code means B2 never answered; each further call would wait out the timeout.
                if exc.code is None:
                    raise
                if exc.code == FILE_NOT_PRESENT:
                    gone += 1
                elif exc.code in RETRY_CODES and wait_s is not None:
                    again.append(f)
                else:
                    failures.append(f"{f['fileName']}: {exc}")
                continue
            extended += 1
        if not again or wait_s is None:
            break
        sleep(wait_s)
        files = again
    return extended, gone, failures


def run(
    session: B2Session, now_s: float, sleep: Callable[[float], None]
) -> tuple[int, str]:
    """One sweep over an authorized session. Returns (exit code, summary line)."""
    lock = session.bucket_lock()
    if reason := lock_problem(lock):
        return FAILED, f"{TAG}: blocked: {reason}"
    if CAPABILITY not in session.capabilities:
        return FAILED, f"{TAG}: blocked: the key lacks {CAPABILITY}"
    files = lockable(session.list_files(BACKUPSTORE_PREFIX))
    if not files:
        return FAILED, f"{TAG}: blocked: no object under {BACKUPSTORE_PREFIX}"
    until_s = int(now_s) + RETENTION_DAYS * 86400
    extended, gone, failures = extend(session, files, until_s * 1000, sleep)
    until = datetime.fromtimestamp(until_s, timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    line = (
        f"{TAG}: extended {extended} of {len(files)} objects to {until}, "
        f"{gone} gone, {session.class_c} Class C"
    )
    faults = setting_faults(lock, session.capabilities)
    if failures:
        faults.insert(0, f"{len(failures)} updates refused, first {failures[0]}")
    if faults:
        return FAILED, f"{line}; FAILED: {'; '.join(faults)}"
    return OK, line


def main(
    argv: list[str] | None = None,
    *,
    _secret: Callable[[str], str] = core.sops_extract,
    _session: Callable[[str, str], B2Session] = B2Session,
    _now: Callable[[], float] = time.time,
    _sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Run one sweep. Exits 0 on a sweep, 1 on a failed one, 75 on an error."""
    ArgumentParser(description=(__doc__ or "").split("\n", 1)[0]).parse_args(argv)
    try:
        session = _session(
            _secret("longhorn_b2_key_id"), _secret("longhorn_b2_application_key")
        )
        if not session.bucket_id:
            session.lookup_bucket(core.longhorn_b2_bucket())
        code, line = run(session, _now(), _sleep)
    except (B2Error, observability.Unreadable) as exc:
        print(f"{TAG}: error: {exc}", file=sys.stderr)
        return TEMP_FAIL
    print(line)
    return code


if __name__ == "__main__":
    sys.exit(main())
