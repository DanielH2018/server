"""A serial commit deploys alone: which commits are serial, and what `decide` promotes around one.

Each `decide` case commits real paths to a throwaway master and publishes some of its commits.
`bento-pdf` stands for any ordinary role and `k8s/services.yml` for any serial path.

Run: uv run pytest scripts/deploy_tools/tests/promote/test_promote_serial.py
"""

import dataclasses

import pytest
from _promote_fakes import CONTEXT, NOW, World, bundle_files
from hypothesis import given
from hypothesis import strategies as st

from deploy_tools import promote
from deploy_tools.promote_lib import serial
from lib.repo_paths import REPO

SERVICES = "k8s/services.yml"
RED = [{"name": CONTEXT, "status": "completed", "conclusion": "failure"}]


def files(**footprints: str) -> dict[str, bytes]:
    body = {n: {"own": v, "footprint": v} for n, v in footprints.items()}
    return bundle_files(body | {"_unclassified": {"own": "u", "footprint": "u"}})


class Clock:
    def __init__(self, on_sleep=lambda now: None) -> None:
        self.now = 0.0
        self.on_sleep = on_sleep

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        self.on_sleep(self.now)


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
        "secrets/cluster-vars.sops.env",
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


def test_a_serial_commit_does_not_wait_behind_one_that_changes_no_tag(master):
    script = master.world.commit_files("tool", {"scripts/a.py": "x"})
    rotation = master.serial()
    master.publish(script, app="0")
    master.publish(rotation)
    assert master.decide().target == rotation


def test_a_change_to_no_tag_deploys_while_the_serial_commit_has_no_bundle(master):
    script = master.world.commit_files("tool", {"scripts/a.py": "x"})
    master.serial()
    master.publish(script, app="0")
    assert master.decide().target == script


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


def test_a_red_commit_before_a_serial_one_is_not_waited_for(master, capsys):
    before, rotation = master.ordinary(), master.serial()
    master.publish(before, check_runs=RED)
    master.publish(rotation)
    clock = Clock()
    assert master.decide(clock).target == rotation
    assert clock.now == 0
    assert f"{rotation} deploys with {before}" in capsys.readouterr().err


def test_a_document_before_a_serial_commit_is_not_waited_for(master, capsys):
    master.world.commit_files("docs", {"docs/a.md": "x"})
    rotation = master.serial()
    master.publish(rotation)
    clock = Clock()
    assert master.decide(clock).target == rotation
    assert clock.now == 0
    assert "deploys with" not in capsys.readouterr().err


def test_a_red_serial_commit_deploys_with_the_fewest_commits_that_follow_it(master):
    rotation, fix, later = master.serial(), master.ordinary(), master.ordinary()
    master.publish(rotation, check_runs=RED)
    master.publish(fix)
    master.publish(later)
    assert master.decide().target == fix


@given(st.lists(st.booleans(), min_size=1, max_size=12))
def test_with_every_commit_ready_no_serial_commit_shares_a_promotion(kinds):
    paths = {
        f"c{n}": [SERVICES if alone else "scripts/a.py"]
        for n, alone in enumerate(kinds)
    }
    pending = list(paths)
    while pending:
        order = [c for g in serial.groups(pending[::-1], paths.__getitem__) for c in g]
        assert sorted(order) == sorted(pending)
        carried = pending[: pending.index(order[0]) + 1]
        assert len(carried) == 1 or not any(
            serial.is_serial(paths[c]) for c in carried
        ), carried
        pending = pending[len(carried) :]
