"""A serial commit deploys alone: which commits are serial, and what `decide` promotes around one.

Each `decide` case commits real paths to a throwaway master and publishes some of its commits.
`bento-pdf` stands for any ordinary role and `k8s/services.yml` for any serial path.

Run: uv run pytest scripts/deploy_tools/tests/promote/test_promote_serial.py
"""

import dataclasses

import pytest
from _promote_fakes import CONTEXT, NOW, World, bundle_files, digest_of
from hypothesis import given
from hypothesis import strategies as st
from test_promote_decide_verification import Clock

from deploy_tools import promote
from deploy_tools.promote_lib import serial
from deploy_tools.promote_lib.verify_promotion import VERDICT_STATUS_CONTEXT
from lib.repo_paths import REPO

SERVICES = "k8s/services.yml"
RED = [{"name": CONTEXT, "status": "completed", "conclusion": "failure"}]


def files(**footprints: str) -> dict[str, bytes]:
    body = {n: {"own": v, "footprint": v} for n, v in footprints.items()}
    return bundle_files(body | {"_unclassified": {"own": "u", "footprint": "u"}})


class Master:
    """A master whose first commit is `prod`, with one method per kind of commit."""

    def __init__(self, tmp_path) -> None:
        self.world = World(tmp_path, size=1)
        self.world.set_prod(self.world.commits[0], files=files(app="0"))
        self.n = 0

    def ordinary(self) -> str:
        self.n += 1
        return self.world.commit_files(
            "app", {"k8s/roles/bento-pdf/a.yml": str(self.n)}
        )

    def serial(self) -> str:
        self.n += 1
        return self.world.commit_files("services", {SERVICES: str(self.n)})

    def publish(self, sha: str, app: str = "", **kwargs) -> None:
        self.world.publish(sha, files=files(app=app or sha), **kwargs)

    def decide(self, clock: Clock | None = None) -> promote.Decision:
        clock = clock or Clock()
        reads = promote.live_reads(self.world.clients(), self.world.repo, "master", NOW)
        return promote.decide(
            dataclasses.replace(reads, sleep=clock.sleep, clock=clock)
        )

    def fail(self, sha: str) -> None:
        """The state after `sha` failed its promotion and the operator cleared the hold."""
        self.world.transport.statuses[sha] = {VERDICT_STATUS_CONTEXT: "failure"}

    def settle(self, sha: str) -> None:
        self.world.set_prod(sha)
        self.world.set_last_good(sha)


@pytest.fixture
def master(tmp_path):
    return Master(tmp_path)


@pytest.mark.parametrize(
    "path",
    [
        "k8s/roles/longhorn/defaults/main.yml",
        "k8s/roles/metallb/defaults/main.yml",
        "k8s/roles/flux/builder.py",
        "secrets/values/a_token.sops.env",
        SERVICES,
    ],
)
def test_a_change_that_is_hard_to_undo_or_reaches_every_service_is_serial(path):
    assert serial.is_serial(["docs/a.md", path])


@pytest.mark.parametrize(
    "paths",
    [
        ["k8s/roles/sonarr/defaults/main.yml"],
        ["k8s/roles/flux/tests/test_flux.py", "k8s/roles/flux/CLAUDE.md"],
        ["scripts/lib/git.py"],
        [],
    ],
)
def test_any_other_change_is_not_serial(paths):
    assert not serial.is_serial(paths)


def test_every_serial_role_is_a_k8s_role_directory():
    """`SERIAL_ROLES` is derived from pin names, so a pin moved to another role must fail here."""
    assert {"longhorn", "metallb", "flux"} <= serial.SERIAL_ROLES
    for role in serial.SERIAL_ROLES:
        assert (REPO / "k8s" / "roles" / role).is_dir(), role


def test_every_serial_path_is_a_file():
    """A renamed service list matches no commit, so the rule would isolate nothing."""
    assert SERVICES in serial.SERIAL_PATHS
    for path in serial.SERIAL_PATHS:
        assert (REPO / path).is_file(), path


def test_what_merged_around_a_serial_commit_deploys_before_and_after_it(master):
    commits = [
        master.ordinary(),
        master.ordinary(),
        master.serial(),
        master.ordinary(),
        master.ordinary(),
    ]
    for sha in commits:
        master.publish(sha)
    promoted = []
    while (decision := master.decide()).verdict == "promote":
        promoted.append(decision.target)
        master.settle(decision.target)
    assert promoted == [commits[1], commits[2], commits[4]]


def test_a_serial_commit_waits_for_the_bundle_of_the_one_before_it(master, capsys):
    before, rotation = master.ordinary(), master.serial()
    master.publish(rotation)
    clock = Clock(lambda now: master.publish(before) if now >= 60 else None)
    assert master.decide(clock).target == before
    assert clock.now == 60
    assert f"waits for the CI or the bundle of {before}" in capsys.readouterr().err


def test_a_commit_that_never_gets_a_bundle_stops_the_wait_at_its_limit(master, capsys):
    before, rotation = master.ordinary(), master.serial()
    master.publish(rotation)
    clock = Clock()
    assert master.decide(clock).target == rotation
    assert clock.now == serial.ISOLATE_WAIT_S
    assert f"{rotation} deploys with {before}" in capsys.readouterr().err


def test_a_red_serial_commit_deploys_with_the_fewest_commits_that_follow_it(master):
    rotation, fix, later = master.serial(), master.ordinary(), master.ordinary()
    master.publish(rotation, check_runs=RED)
    master.publish(fix)
    master.publish(later)
    assert master.decide().target == fix


@pytest.mark.parametrize("kind", ["serial", "ordinary"])
def test_after_a_failed_promotion_the_newest_commit_deploys(master, kind):
    broken, unrelated, fix = getattr(master, kind)(), master.ordinary(), master.serial()
    for sha in (broken, unrelated, fix):
        master.publish(sha)
    assert master.decide().target != fix
    master.fail(broken)
    assert master.decide().target == fix


def test_after_a_failed_commit_stays_on_prod_the_newest_commit_deploys(master):
    broken, unrelated, fix = master.ordinary(), master.serial(), master.ordinary()
    for sha in (broken, unrelated, fix):
        master.publish(sha)
    master.world.set_prod(broken)
    master.world.transport.tags["held"] = digest_of(broken)
    assert master.decide().target == unrelated
    master.fail(broken)
    assert master.decide().target == fix


def test_a_failed_serial_commit_with_no_fix_yet_deploys_again(master):
    broken = master.serial()
    master.publish(broken)
    master.fail(broken)
    assert master.decide().target == broken


def test_a_change_that_a_later_commit_undid_does_not_deploy_before_a_serial_one(master):
    change, revert, rotation = master.ordinary(), master.ordinary(), master.serial()
    master.publish(change, app="broken")
    master.publish(revert, app="0")
    master.publish(rotation)
    assert master.decide().target == rotation


@given(st.lists(st.booleans(), min_size=1, max_size=12))
def test_with_every_commit_ready_no_serial_commit_shares_a_promotion(kinds):
    paths = {
        f"c{n}": [SERVICES if alone else "scripts/a.py"]
        for n, alone in enumerate(kinds)
    }
    pending = list(paths)
    while pending:
        order = [
            c
            for g in serial.groups(
                "prod", pending[::-1], paths.__getitem__, lambda commit: False
            )
            for c in g
        ]
        assert sorted(order) == sorted(pending)
        carried = pending[: pending.index(order[0]) + 1]
        assert len(carried) == 1 or not any(
            serial.is_serial(paths[c]) for c in carried
        ), carried
        pending = pending[len(carried) :]


@given(st.lists(st.booleans(), min_size=1, max_size=12), st.data())
def test_a_range_with_a_failed_commit_in_it_or_on_prod_is_tried_newest_first(
    kinds, data
):
    paths = {f"c{n}": [SERVICES if alone else "a.py"] for n, alone in enumerate(kinds)}
    newest_first = tuple(paths)[::-1]
    broken = data.draw(st.sampled_from(("prod", *newest_first)))
    assert serial.groups("prod", newest_first, paths.__getitem__, broken.__eq__) == (
        newest_first,
    )
