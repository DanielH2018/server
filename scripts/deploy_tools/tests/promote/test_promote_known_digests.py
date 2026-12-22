"""`promote.py known-digests` against `World`'s fake forge.

Run: uv run pytest scripts/deploy_tools/tests/promote/test_promote_known_digests.py
"""

import pytest
from _promote_fakes import World, digest_of
from lib import image_digests

from deploy_tools import forge
from deploy_tools.promote_lib import known_digests

OLD = {"nut:sha-000000000001": "sha256:" + "a1" * 32}
NEW = {"nut:sha-000000000002": "sha256:" + "b2" * 32}
SEEDED = image_digests.parse(known_digests.SEED.read_text())


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def _recording(digests: dict[str, str]) -> dict[str, bytes]:
    return {image_digests.BUNDLE_FILE: image_digests.dump(digests).encode()}


def _known(world, sha: str) -> dict[str, str]:
    return known_digests.known_digests(world.clients(), sha, world.repo)


def test_the_newest_published_ancestor_answers_before_prod(world):
    _, c1, c2, tip = world.commits
    world.publish(c1, files=_recording(OLD))
    world.set_prod(c1)
    world.publish(c2, files=_recording(NEW))
    assert _known(world, tip) == NEW
    assert world.run.verified == [digest_of(c2)]


def test_a_second_run_for_one_commit_reads_that_commits_own_bundle(world):
    _, c1, _, tip = world.commits
    world.publish(c1, files=_recording(OLD))
    world.publish(tip, files=_recording(NEW))
    assert _known(world, tip) == NEW


def test_prod_answers_when_no_commit_in_reach_is_published(world):
    side = world.branch_commit()
    world.set_prod(side, files=_recording(OLD))
    assert _known(world, world.commits[-1]) == OLD


def test_a_bundle_cosign_refuses_answers_nothing(world):
    _, c1, c2, tip = world.commits
    world.publish(c1, files=_recording(OLD))
    world.publish(c2, files=_recording(NEW))
    world.run.cosign_fails_for = {digest_of(c2)}
    with pytest.raises(forge.ForgeError, match="cosign verify"):
        _known(world, tip)


def test_a_bundle_that_records_no_digests_leaves_the_seed(world):
    world.publish(world.commits[1])
    assert _known(world, world.commits[-1]) == SEEDED


def test_a_malformed_record_is_refused(world):
    world.publish(
        world.commits[1], files={image_digests.BUNDLE_FILE: b'{"nut:latest": "x"}'}
    )
    with pytest.raises(ValueError, match="nut:latest"):
        _known(world, world.commits[-1])
