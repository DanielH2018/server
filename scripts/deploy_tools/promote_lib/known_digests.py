"""`promote.py known-digests SHA OUT`: write the image digests the newest signed bundle records.

The `images` job reuses a digest this file names and builds every other image, so the file must
come from a bundle this workflow signed. Each candidate tag is resolved to a digest, `cosign`
verifies that digest, and the bundle is then read by the digest.

The candidates are the `sha-<commit>` bundles of SHA and its first-parent ancestors, newest
first, then `prod`. SHA's own comes first so a second run for one commit reuses what the first
run pushed. The first bundle that exists answers alone, because each bundle records every image.

A bundle that records no digests answers with none, and so does a registry with no bundle. Every
image is then built.

An earlier run may not have published yet. When the answer lacks an image of the render in OUT
and a newer commit has no bundle, the command reads again for up to WAIT_S, so two runs close
together build that image once. A dispatched run counts SHA itself as such a commit, because
SHA's own run may still be on its way. The wait ends with the last bundle read, so a commit
that never publishes, or a read that fails, costs only the wait.
"""

import argparse
import os
import sys
import time
from argparse import Namespace
from collections.abc import Callable, Collection
from dataclasses import dataclass
from pathlib import Path

from deploy_tools import ci_images, forge
from deploy_tools.artifact_retention import PROD_TAG
from lib import image_digests
from lib.exit_codes import FAILED, OK
from lib.git import git
from lib.repo_paths import REPO

# How many commits back a published bundle is looked for before `prod` answers.
ANCESTORS_MAX = 20
# The wait for an earlier run's bundle. It runs inside the `contexts` job of promote.yml, so it
# leaves that job's timeout-minutes room for its other steps.
WAIT_S = 180
POLL_S = 10


def add_parser(commands: argparse._SubParsersAction) -> None:
    cmd = commands.add_parser(
        "known-digests",
        help="write the image digests the newest signed bundle records",
    )
    cmd.add_argument("sha", help="the commit being published")
    cmd.add_argument(
        "out",
        type=Path,
        help=f"the render's output directory, which {image_digests.KNOWN_FILE} goes in",
    )


def _candidates(sha: str, repo: Path) -> list[str]:
    log = git(
        "rev-list", "--first-parent", f"--max-count={ANCESTORS_MAX}", sha, cwd=repo
    )
    return [*(f"sha-{commit}" for commit in log.stdout.split()), PROD_TAG]


@dataclass(frozen=True)
class _Answer:
    """One read of the bundles.

    Attributes:
        record: the digest of each `<name>:<content tag>`, empty when no bundle records any.
        source: the tag of the bundle that records them, or "" when none does.
        unpublished: the `sha-` tags newer than the bundle that answered, which name none.
    """

    record: dict[str, str]
    source: str
    unpublished: tuple[str, ...]


def _newest(f: forge.Forge, sha: str, repo: Path) -> _Answer:
    """What the newest signed bundle at or before `sha` records.

    Raises:
        forge.ForgeError: a registry read failed, or cosign refused the bundle's signature.
        ValueError: the bundle's record is malformed.
    """
    record, source, unpublished = {}, "", []
    for reference in _candidates(sha, repo):
        digest = f.registry.digest(reference)
        if digest is None:
            if reference != PROD_TAG:
                unpublished.append(reference)
            continue
        f.cosign.verify(digest)
        files = f.registry.bundle(digest)
        if files is None:
            raise forge.ForgeError(f"{reference} names {digest}, which is not served")
        found = files.get(image_digests.BUNDLE_FILE)
        if found is not None:
            record, source = image_digests.parse(found.decode()), reference
        break
    return _Answer(record, source, tuple(unpublished))


def known_digests(
    f: forge.Forge,
    sha: str,
    repo: Path = REPO,
    images: Collection[str] = (),
    dispatched: bool = False,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, str]:
    """The digests the newest signed bundle at or before `sha` records.

    Args:
        images: each `<name>:<content tag>` the render holds. While the answer lacks one and an
            earlier run may still publish, the bundles are read again, for up to WAIT_S.
        dispatched: `sha`'s own run may be that earlier run.

    Raises:
        forge.ForgeError: a registry read failed, or cosign refused the bundle's signature, on
            the first read. A later read that fails is tried again until the wait ends.
        ValueError: the bundle's record is malformed, on the first read.
    """
    answer = _newest(f, sha, repo)
    deadline = clock() + WAIT_S
    said = False
    while not set(images) <= answer.record.keys():
        awaited = [
            tag for tag in answer.unpublished if dispatched or tag != f"sha-{sha}"
        ]
        if not awaited:
            break
        if clock() >= deadline:
            print(f"no more waiting after {WAIT_S}s for {', '.join(awaited)}")
            break
        if not said:
            print(f"waiting up to {WAIT_S}s for the bundle of {', '.join(awaited)}")
            said = True
        sleep(POLL_S)
        try:
            if any(f.registry.digest(tag) is not None for tag in awaited):
                answer = _newest(f, sha, repo)
        except (forge.ForgeError, ValueError) as err:
            # A bundle is tagged before it is signed, so cosign can refuse it for a moment.
            print(f"::warning::known-digests: {err}; reading it again")
    if answer.source:
        print(f"{answer.source} records the image digests")
    else:
        print("no published bundle records image digests, so every image is built")
    return answer.record


def rendered_images(out: Path) -> list[str]:
    """Each `<name>:<content tag>` of the render in `out`, or none when it cannot be read.

    With none there is nothing to wait for, and `ci_images.py reuse` reports the render's fault.
    """
    try:
        return [f"{name}:{tag}" for name, tag in ci_images.plan(out)]
    except (ci_images.Refused, OSError, ValueError) as err:
        print(f"::warning::known-digests: not waiting for an earlier bundle: {err}")
        return []


def run(f: forge.Forge, args: Namespace) -> int:
    try:
        digests = known_digests(
            f,
            args.sha,
            images=rendered_images(args.out),
            dispatched=os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch",
        )
    except (forge.ForgeError, ValueError) as err:
        print(f"::error::known-digests: {err}", file=sys.stderr)
        return FAILED
    (args.out / image_digests.KNOWN_FILE).write_text(image_digests.dump(digests))
    return OK
