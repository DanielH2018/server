"""The bundle `decide`'s own run uploads: the wait for it, and the reads that follow right after it.

promote.yml starts the `promote` job beside `publish`, so its setup overlaps the upload.
`wait_published` then holds `decide` until this run's `publish` job has succeeded, and ends at
once when that job failed. It reads the job, not the tag, because a second run of one commit
finds the first run's tag already there.

`decide` then reads the registry a second or two after the push. GHCR has answered 404 for a tag
that exists, and a failed read ends the run, after which nothing tries the commit again until the
next merge. So `patient` repeats each read of a bundle that fails or answers absent.
"""

import sys
import time
from collections.abc import Callable
from dataclasses import replace
from functools import partial

from lib.progress import OnChange

from deploy_tools import forge
from deploy_tools.promote_lib.prune import READ_ERRORS
from deploy_tools.promote_lib.reads import Reads

PUBLISH_JOB = "publish"
# Above `publish`'s own limit of 10 minutes, with room for its runner to start.
PUBLISH_WAIT_S = 12 * 60
# A poll is one of the 1,000 GitHub reads an hour that every job of the repository shares. The
# setup outlasts most uploads, so most runs read once.
PUBLISH_POLL_S = 3
# Waited before each repeat of a read, about half a minute in all.
READ_PAUSES_S = (2, 4, 8, 16)


def wait_published(
    f: forge.Forge,
    run_id: str,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> str:
    """Wait for the `publish` job of the workflow run `run_id` to succeed.

    A read of the run's jobs that fails is tried again until the wait ends.

    Returns:
        "" once the job succeeded, else why this run has no bundle to promote.
    """
    deadline = clock() + PUBLISH_WAIT_S
    progress = OnChange(partial(print, file=sys.stderr, flush=True))
    while True:
        try:
            jobs = f.github.run_jobs(run_id)
            job = next((j for j in jobs if j.get("name") == PUBLISH_JOB), {})
            state = job.get("conclusion") or job.get("status") or "not listed"
        except READ_ERRORS as err:
            job, state = {}, f"unread ({err})"
        if job.get("status") == "completed":
            if state == "success":
                return ""
            return f"the {PUBLISH_JOB} job of run {run_id} ended as {state}"
        if clock() >= deadline:
            return (
                f"the {PUBLISH_JOB} job of run {run_id} is {state} after "
                f"{PUBLISH_WAIT_S // 60} minutes"
            )
        progress(f"promote.py: waiting for this run's {PUBLISH_JOB} job: {state}")
        sleep(PUBLISH_POLL_S)


def patient(reads: Reads, commit: str) -> Reads:
    """`reads`, with each read of a bundle repeated while it fails or answers absent.

    The tag of another commit than `commit`, which this run published, may truly be absent, so
    its 404 stands at once.
    """

    def again[T](read: Callable[[], T]) -> T:
        for pause in READ_PAUSES_S:
            try:
                answer = read()
            except READ_ERRORS:
                pass
            else:
                if answer is not None:
                    return answer
            reads.sleep(pause)
        return read()

    def tag(sha: str) -> str | None:
        if sha != commit:
            return reads.tag(sha)
        digest = again(lambda: reads.tag(sha))
        if digest is None:
            name = f"sha-{sha}"
            raise forge.ForgeError(
                f"{name} reads absent after this run published it, so GHCR's 404 "
                f"({reads.not_found(name)}) is a failed read"
            )
        return digest

    def verified(digest: str) -> bool:
        reads.verify(digest)
        return True

    def verify(digest: str) -> None:
        again(lambda: verified(digest))

    return replace(
        reads,
        tag=tag,
        verify=verify,
        bundle=lambda ref: again(lambda: reads.bundle(ref)),
    )
