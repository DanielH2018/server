"""`promote.py known-digests SHA OUT`: write the image digests the newest signed bundle records.

The `images` job reuses a digest this file names and builds every other image, so the file must
come from a bundle this workflow signed. Each candidate tag is resolved to a digest, `cosign`
verifies that digest, and the bundle is then read by the digest.

The candidates are the `sha-<commit>` bundles of SHA and its first-parent ancestors, newest
first, then `prod`. SHA's own comes first so a second run for one commit reuses what the first
run pushed. The first bundle that exists answers alone, because each bundle records every image.

A bundle that records no digests answers with `SEED`, and so does a registry with no bundle.
"""

import argparse
import sys
from argparse import Namespace
from pathlib import Path

from deploy_tools import forge
from deploy_tools.artifact_retention import PROD_TAG
from lib import image_digests
from lib.exit_codes import FAILED, OK
from lib.git import git
from lib.repo_paths import REPO

# How many commits back a published bundle is looked for before `prod` answers.
ANCESTORS_MAX = 20
SEED = Path(__file__).with_name("image_digests_seed.json")


def add_parser(commands: argparse._SubParsersAction) -> None:
    cmd = commands.add_parser(
        "known-digests",
        help="write the image digests the newest signed bundle records",
    )
    cmd.add_argument("sha", help="the commit being published")
    cmd.add_argument(
        "out", type=Path, help=f"the directory {image_digests.KNOWN_FILE} goes in"
    )


def _candidates(sha: str, repo: Path) -> list[str]:
    log = git(
        "rev-list", "--first-parent", f"--max-count={ANCESTORS_MAX}", sha, cwd=repo
    )
    return [*(f"sha-{commit}" for commit in log.stdout.split()), PROD_TAG]


def known_digests(f: forge.Forge, sha: str, repo: Path = REPO) -> dict[str, str]:
    """The digests the newest signed bundle at or before `sha` records.

    Raises:
        forge.ForgeError: a registry read failed, or cosign refused the bundle's signature.
        ValueError: the bundle's record is malformed.
    """
    for reference in _candidates(sha, repo):
        digest = f.registry.digest(reference)
        if digest is None:
            continue
        f.cosign.verify(digest)
        files = f.registry.bundle(digest)
        if files is None:
            raise forge.ForgeError(f"{reference} names {digest}, which is not served")
        record = files.get(image_digests.BUNDLE_FILE)
        if record is None:
            break
        print(f"{reference} records the image digests")
        return image_digests.parse(record.decode())
    print("no published bundle records image digests, so the seed answers")
    return image_digests.parse(SEED.read_text())


def run(f: forge.Forge, args: Namespace) -> int:
    try:
        digests = known_digests(f, args.sha)
    except (forge.ForgeError, ValueError) as err:
        print(f"::error::known-digests: {err}", file=sys.stderr)
        return FAILED
    (args.out / image_digests.KNOWN_FILE).write_text(image_digests.dump(digests))
    return OK
