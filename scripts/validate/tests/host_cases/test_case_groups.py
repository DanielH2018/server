"""`case_groups`: two concurrent groups share no scratch file, no debs label and no failure.

Each group's output is one block, and its `[DONE]` line names a chained group's slowest cases.
"""

import subprocess
import time
from pathlib import Path

from validate.host_package_cases import Cases
from validate.validate_lib import case_groups
from validate.validate_lib.host_container import PORT, Container, expect


def _prepared(tmp_path: Path) -> Cases:
    """A `Cases` holding one deb, made without `__init__`, which needs two built releases."""
    debs = tmp_path / "work" / "debs"
    debs.mkdir(parents=True)
    (debs / "real-pi.deb").write_bytes(b"real")
    cases = object.__new__(Cases)
    cases.work = tmp_path / "work"
    cases.debs = {"pi-head": debs / "real-pi.deb"}
    cases.versions = {"pi-head": "1.0"}
    cases.passed = []
    cases.failed = []
    cases.no_verdict = []
    cases.image = "homelab-host-test:24.04"
    return cases


def test_a_groups_seal_and_failure_stay_out_of_the_other_group(tmp_path):
    cases = _prepared(tmp_path)
    sealing = case_groups.isolate(cases, "by_hand")
    other = case_groups.isolate(cases, "bootstrap_repo_case")

    sealed = sealing.work / "debs" / "sealed-pi.deb"
    sealed.write_bytes(b"sealed")
    sealing.debs["pi-head"] = sealed
    sealing.versions["pi-head"] = "1.0.sealed"
    (sealing.work / "repo" / "InRelease").write_text("by_hand's index")
    (sealing.work / "debs" / "real-pi.deb").write_bytes(b"overwritten")
    sealing.failed.append("by_hand")

    assert {
        "other_pi_head": other.debs["pi-head"].read_bytes(),
        "other_version": other.versions["pi-head"],
        "other_repo": sorted(p.name for p in (other.work / "repo").iterdir()),
        "prepared_deb": (cases.work / "debs" / "real-pi.deb").read_bytes(),
        "failed": (cases.failed, other.failed),
        "image": other.image,
    } == {
        "other_pi_head": b"real",
        "other_version": "1.0",
        "other_repo": [],
        "prepared_deb": b"real",
        "failed": ([], []),
        "image": "homelab-host-test:24.04",
    }


class _Container(Container):
    """Answers `Cases.case`'s checks around a body as a container with a fetched list would."""

    def __init__(self) -> None:
        self.name = "homelab-host-test-upgrade"

    def log_size(self) -> int:
        return 0

    def log_since(self, offset: int) -> str:
        return '"GET /dists/homelab/InRelease HTTP/1.1" 200 -'

    def ok(self, script: str) -> str:
        return f"127.0.0.1:{PORT}_dists_homelab_InRelease"

    def sh(self, script: str, timeout: int = 900) -> subprocess.CompletedProcess:
        return subprocess.CompletedProcess(script, 0, stdout="", stderr="")


def test_a_case_records_its_seconds_whether_it_passes_or_fails(tmp_path):
    cases = _prepared(tmp_path)
    cases.box = "10.0.0.215"
    group = case_groups.isolate(cases, "chain")

    def fails() -> None:
        time.sleep(0.05)
        expect(False, "it was told to fail")

    Cases.case(group, _Container(), "passes", lambda: time.sleep(0.05))
    Cases.case(group, _Container(), "fails", fails)

    assert {
        "verdicts": (group.passed, group.failed),
        "timed": sorted(name for name, s in group.case_seconds.items() if s >= 0.05),
    } == {"verdicts": (["passes"], ["fails"]), "timed": ["fails", "passes"]}
