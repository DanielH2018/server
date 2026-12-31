"""The source-guard drill's verdicts and the one cluster it may reach (`source_guard_drill.py`).

Run: uv run pytest scripts/deploy_tools/tests/release/test_source_guard_drill.py
"""

import json

import pytest
from deploy_tools import source_guard_drill as guard

WANTED = guard.State(12, 10, 12)


class _Cluster(guard.Drill):
    """A cluster that holds one bundle per source and logs `refusals` refused updates."""

    def __init__(self, tmp_path, prod: int, refusals: int) -> None:
        super().__init__("registry", "push", tmp_path)
        self.held = {"homelab": prod, "last-good": 10}
        self.log = f"{guard.REFUSAL}\n" * refusals
        self.calls: list[tuple[str, ...]] = []

    def run(self, *argv: str, stdin: str | None = None, check: bool = True) -> str:
        self.calls.append(argv)
        if "logs" in argv:
            return self.log
        if "configmap" in argv:
            return str(self.held["homelab"])
        name = argv[argv.index(guard.OCI) + 1]
        metadata = {guard.POSITION: str(self.held[name])}
        return json.dumps({"status": {"artifact": {"metadata": metadata}}})


@pytest.fixture(autouse=True)
def no_wait(monkeypatch):
    monkeypatch.setattr(guard, "HOLD_SECONDS", 0)
    monkeypatch.setattr(guard, "WAIT_SECONDS", 0)


@pytest.mark.parametrize(
    ("prod", "refusals", "passed"),
    [(12, 1, True), (12, 0, False), (5, 1, False)],
    ids=["refused", "never-polled", "moved"],
)
def test_a_hold_passes_only_when_nothing_moved_and_the_policy_refused(
    tmp_path, prod, refusals, passed
):
    cluster = _Cluster(tmp_path, prod, refusals)
    cluster.holds("case", WANTED)
    assert [ok for _, ok, _ in cluster.results] == [passed]


@pytest.mark.parametrize(("prod", "passed"), [(12, True), (5, False)])
def test_a_change_passes_only_when_the_cluster_reaches_it(tmp_path, prod, passed):
    cluster = _Cluster(tmp_path, prod, 0)
    cluster.reaches("case", WANTED)
    assert [ok for _, ok, _ in cluster.results] == [passed]
    # Every read names the drill's own cluster, never the caller's current context.
    assert {call[:3] for call in cluster.calls} == {
        ("kubectl", "--context", "kind-drill")
    }


def test_the_drill_runs_the_roles_own_policy_against_its_own_repository():
    docs = guard.deferred_documents("kind-zot:5006")
    source = docs["OCIRepository", "homelab"]["spec"]
    policy = docs["ValidatingAdmissionPolicy", guard.POLICY]["spec"]
    assert source["url"] == "oci://kind-zot:5006/guard" and "verify" not in source
    assert source["url"] in policy["matchConditions"][0]["expression"]
    assert guard.REFUSAL in policy["validations"][0]["message"]
