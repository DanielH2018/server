"""`promote.py decide --published-by`: the wait for the run's own upload, and the reads after it.

Run: uv run pytest scripts/deploy_tools/tests/promote/test_promote_own_bundle.py
"""

import pytest

from deploy_tools.promote_lib import own_bundle
from _promote_fakes import World, digest_of

RUN = "77"
JOBS = f"/repos/DanielH2018/server/actions/runs/{RUN}/jobs"


class Uploading(World):
    """A world whose `prod` is one commit behind the tip that run 77 uploads."""

    def __init__(self, tmp_path):
        super().__init__(tmp_path)
        self.prior, self.tip = self.commits[-2:]
        self.set_prod(self.prior)
        self.publish_job("in_progress")

    def publish_job(self, status: str, conclusion: str | None = None) -> None:
        self.transport.jobs[int(RUN)] = [
            {"name": "render", "status": "completed", "conclusion": "skipped"},
            {"name": "publish", "status": status, "conclusion": conclusion},
        ]

    def upload(self) -> None:
        self.publish(self.tip)
        self.publish_job("completed", "success")

    def on_pause(self, *steps):
        """A `sleep` that runs one of `steps` per pause, and none after the last."""
        left = list(steps)

        def sleep(seconds: float) -> None:
            self.retry_pauses.append(seconds)
            if left:
                left.pop(0)()

        return sleep

    def decide_own(self, monkeypatch, capsys, *steps):
        return self.decide(
            monkeypatch,
            capsys,
            trigger=self.tip,
            published_by=RUN,
            sleep=self.on_pause(*steps),
        )


@pytest.fixture
def world(tmp_path):
    return Uploading(tmp_path)


def test_decide_reads_the_registry_only_once_the_upload_ended(
    world, monkeypatch, capsys
):
    asked = []

    def still_uploading():
        asked.extend(world.transport.registry_requests())

    result = world.decide_own(monkeypatch, capsys, still_uploading, world.upload)
    assert asked == []
    assert world.retry_pauses == [own_bundle.PUBLISH_POLL_S] * 2
    assert (result.exit_code, result.outputs["target"]) == (0, world.tip)


def test_an_older_tag_of_the_commit_does_not_end_the_wait(world, monkeypatch, capsys):
    """A second run of one commit finds the first run's tag before its own upload ends."""
    world.publish(world.tip)
    world.decide_own(monkeypatch, capsys, world.upload)
    assert world.retry_pauses == [own_bundle.PUBLISH_POLL_S]


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "skipped"])
def test_an_upload_that_did_not_succeed_moves_nothing(
    world, monkeypatch, capsys, conclusion
):
    world.publish(world.tip)
    world.publish_job("completed", conclusion)
    result = world.decide_own(monkeypatch, capsys)
    assert (result.exit_code, result.outputs["verdict"]) == (1, "error")
    assert f"the publish job of run {RUN} ended as {conclusion}" in result.stderr
    assert world.retry_pauses == []
    assert world.transport.registry_requests() == []


def test_a_failed_read_of_the_jobs_is_read_again(world, monkeypatch, capsys):
    world.transport.api_forced[JOBS] = 502

    def answer():
        del world.transport.api_forced[JOBS]
        world.upload()

    result = world.decide_own(monkeypatch, capsys, answer)
    assert (result.exit_code, result.outputs["target"]) == (0, world.tip)


def test_the_wait_ends_at_its_limit(world):
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    reason = own_bundle.wait_published(world.clients(None), RUN, sleep, lambda: now[0])
    assert reason == f"the publish job of run {RUN} is in_progress after 12 minutes"
    assert now[0] == own_bundle.PUBLISH_WAIT_S


@pytest.mark.parametrize("fault", ["tag", "bundle", "signature"])
def test_a_read_of_the_uploaded_bundle_that_fails_once_is_repeated(
    world, monkeypatch, capsys, fault
):
    world.upload()
    digest = digest_of(world.tip)
    if fault == "tag":
        world.transport.forced[f"sha-{world.tip}"] = 404
        repair = world.transport.forced.clear
    elif fault == "bundle":
        world.transport.forced[digest] = 404
        repair = world.transport.forced.clear
    else:
        world.run.cosign_fails_for = {digest}
        repair = world.run.cosign_fails_for.clear
    result = world.decide_own(monkeypatch, capsys, repair)
    assert (result.exit_code, result.outputs["target"]) == (0, world.tip)
    assert len(world.retry_pauses) >= 1


def test_an_uploaded_tag_that_stays_absent_moves_nothing(world, monkeypatch, capsys):
    """Its 404 is GHCR's failure, so `prod` does not move to an older commit instead."""
    world.upload()
    world.transport.forced[f"sha-{world.tip}"] = 404
    result = world.decide_own(monkeypatch, capsys)
    assert (result.exit_code, result.outputs["verdict"]) == (1, "error")
    assert f"sha-{world.tip} reads absent after this run published it" in result.stderr


def test_another_commits_absent_tag_is_skipped_at_once(world, monkeypatch, capsys):
    world.upload()
    world.commit("a newer commit whose own run has not published it")
    result = world.decide_own(monkeypatch, capsys)
    assert (result.exit_code, result.outputs["target"]) == (0, world.tip)
    assert world.retry_pauses == []
