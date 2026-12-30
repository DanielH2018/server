"""`promote.py known-digests` against `World`'s fake forge.

Run: uv run pytest scripts/deploy_tools/tests/promote/test_promote_known_digests.py
"""

import pytest
import yaml
from _promote_fakes import World, digest_of
from lib import image_digests, yaml_fast
from lib.repo_paths import REPO

from deploy_tools import forge
from deploy_tools.promote_lib import known_digests

OLD = {"nut:sha-000000000001": "sha256:" + "a1" * 32}
NEW = {"nut:sha-000000000002": "sha256:" + "b2" * 32}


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


def test_a_bundle_cosign_refuses_answers_nothing(world):
    _, c1, c2, tip = world.commits
    world.publish(c1, files=_recording(OLD))
    world.publish(c2, files=_recording(NEW))
    world.run.cosign_fails_for = {digest_of(c2)}
    with pytest.raises(forge.ForgeError, match="cosign verify"):
        _known(world, tip)


def _waiting(world, sha, images, during_sleep=lambda: None, dispatched=False):
    """`known_digests` on a clock only its own sleeps move, and the seconds it slept."""
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        during_sleep()

    found = known_digests.known_digests(
        world.clients(),
        sha,
        world.repo,
        images=images,
        dispatched=dispatched,
        sleep=sleep,
        clock=lambda: sum(slept),
    )
    return found, sum(slept)


def test_an_earlier_run_that_publishes_during_the_wait_answers(world):
    _, c1, c2, tip = world.commits
    world.publish(c1, files=_recording(OLD))
    found, waited = _waiting(
        world, tip, NEW, lambda: world.publish(c2, files=_recording(NEW))
    )
    assert found == NEW
    assert waited == known_digests.POLL_S


def test_a_bundle_that_never_comes_ends_the_wait_with_the_older_answer(world):
    _, c1, _, tip = world.commits
    world.publish(c1, files=_recording(OLD))
    found, waited = _waiting(world, tip, NEW)
    assert found == OLD
    assert waited == known_digests.WAIT_S


def test_a_read_that_keeps_failing_in_the_wait_keeps_the_older_answer(world):
    _, c1, c2, tip = world.commits
    world.publish(c1, files=_recording(OLD))
    world.run.cosign_fails_for = {digest_of(c2)}
    found, waited = _waiting(
        world, tip, NEW, lambda: world.publish(c2, files=_recording(NEW))
    )
    assert found == OLD
    assert waited == known_digests.WAIT_S


def test_a_bundle_not_yet_signed_is_read_again(world):
    _, c1, c2, tip = world.commits
    world.publish(c1, files=_recording(OLD))
    world.run.cosign_fails_for = {digest_of(c2)}

    def publish_then_sign() -> None:
        if f"sha-{c2}" in world.transport.tags:
            world.run.cosign_fails_for = set()
        world.publish(c2, files=_recording(NEW))

    assert _waiting(world, tip, NEW, publish_then_sign)[0] == NEW


def test_a_render_the_record_covers_does_not_wait(world):
    _, c1, _, tip = world.commits
    world.publish(c1, files=_recording(OLD))
    assert _waiting(world, tip, OLD) == (OLD, 0)


@pytest.mark.parametrize(("dispatched", "answer"), [(False, OLD), (True, NEW)])
def test_only_a_dispatched_run_waits_for_its_own_commit(world, dispatched, answer):
    _, _, c2, tip = world.commits
    world.publish(c2, files=_recording(OLD))
    found, _ = _waiting(
        world,
        tip,
        NEW,
        lambda: world.publish(tip, files=_recording(NEW)),
        dispatched,
    )
    assert found == answer


def test_a_render_that_cannot_be_read_leaves_nothing_to_wait_for(tmp_path):
    assert known_digests.rendered_images(tmp_path) == []


def test_the_wait_leaves_the_contexts_job_two_minutes_for_its_steps():
    text = (REPO / ".github/workflows/promote.yml").read_text()
    workflow = yaml.load(text, Loader=yaml_fast.Loader)
    job_s = workflow["jobs"]["contexts"]["timeout-minutes"] * 60
    assert known_digests.WAIT_S + 120 <= job_s
