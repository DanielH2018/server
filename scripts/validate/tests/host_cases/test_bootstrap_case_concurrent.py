"""bootstrap_case's planned items run concurrently and keep their verdicts.

Each test drives `bootstrap_case.run` with the scratch clones, the kit and the seed stubbed and
`Container` replaced by a fake that answers as the script's real run would, so no Docker is
needed.

Run: uv run pytest scripts/validate/tests/host_cases/test_bootstrap_case_concurrent.py
"""

from _helpers import partial_fake
from validate.host_package_cases import Cases
import re
import subprocess
from pathlib import Path
from typing import ClassVar

import pytest
from validate.validate_lib import bootstrap_case as case

PREFIX = "homelab-host-test-bootstrap-"


def _green_output(item: case.Planned) -> tuple[str, str]:
    """A green run's stdout and apt-get call log for `item`."""
    packages = ("homelab-tools", "homelab-updater", f"homelab-{item.host}")
    debs = " ".join(f"/tmp/w/debs/{p}_0.1+gabc_all.deb" for p in packages)
    calls = f"install -y {debs}\n"
    simulated = (*packages, "log2ram") if item.host == "daniel-pi0" else packages
    stdout = f"{item.marker}\n" + "".join(
        f"Inst {p} (0.1+gabc local-deb [all])\n" for p in simulated
    )
    return stdout, calls


class FakeContainer:
    """A container whose script run answers from the planned item its label names."""

    planned: ClassVar[dict[str, case.Planned]] = {}
    # An item's label, the exit status its script run has in place of the planned one, and
    # whether that run prints the item's refusal.
    misbehaving: ClassVar[tuple[str, int, bool]]

    def __init__(
        self, image, name, work, hostname="daniel-pi0", mounts=(), network=None
    ):
        self.name, self.hostname, self.mounts = name, hostname, mounts
        self.item = self.planned[name.removeprefix(PREFIX)]
        self.calls = ""

    def boot(self, python: str) -> None:
        pass

    def remove(self) -> None:
        pass

    def ok(self, script: str) -> str:
        show = re.match(r"systemctl show -P (\w+) (\S+)$", script)
        if show:
            prop, unit = show.groups()
            if case.UNITS.get(self.hostname) != unit:
                return "not-found"
            return {"LoadState": "loaded", "UnitFileState": "disabled"}.get(
                prop, "inactive"
            )
        if script.startswith("id -nG"):
            return "ubuntu ssh-users\n"
        if script.startswith("systemctl is-enabled"):
            return "masked\n"
        if script == "getent passwd":
            return "".join(
                f"{name}:x:{uid}:{uid}::/:/bin/sh\n"
                for _, name, uid, *_ in map(
                    str.split, case.declared_users(self.hostname).splitlines()
                )
            )
        return ""

    def read(self, path: str) -> str:
        if path == case.APT_CALLS:
            return self.calls
        return "/swapfile none swap sw 0 0\n"

    def sh(self, script: str, timeout: int = 900) -> subprocess.CompletedProcess:
        item = self.item
        label, status, refuses = self.misbehaving
        if item.label == label:
            stderr = item.refusal if refuses else "boom"
            return subprocess.CompletedProcess(script, status, "", stderr)
        if item.refusal is None:
            stdout, self.calls = _green_output(item)
            return subprocess.CompletedProcess(script, 0, stdout, "")
        if item.apt_says is not None:
            self.calls = "install -y /tmp/w/debs/homelab-daniel-box_0.1_all.deb\n"
        return subprocess.CompletedProcess(script, 1, item.apt_says or "", item.refusal)


def _run(
    monkeypatch, tmp_path: Path, misbehaving: tuple[str, int, bool]
) -> tuple[Cases, dict[str, case.Planned]]:
    """Run every bootstrap case on fake containers; returns the cases and the plan by label."""
    green = tmp_path / "bootstrap-kit" / "green"
    green.mkdir(parents=True)
    (green / "k3s").write_text("k3s")
    gating = case.selected(case.plan(tmp_path, green), k3s_download=False)
    planned = {p.label: p for p in gating}

    def made(out: Path) -> Path:
        out.mkdir(parents=True, exist_ok=True)
        return out

    monkeypatch.setattr(case, "scratch_clone", made)
    monkeypatch.setattr(case, "red_clone", lambda clone, out: made(out))
    monkeypatch.setattr(case, "fixture_clone", lambda clone, out: made(out))
    monkeypatch.setattr(case, "stock_kit", lambda cases, clone, kit: None)
    monkeypatch.setattr(case, "stock_seed", lambda kit, seed: made(seed))
    monkeypatch.setattr(FakeContainer, "planned", planned)
    monkeypatch.setattr(FakeContainer, "misbehaving", misbehaving, raising=False)
    monkeypatch.setattr(case, "Container", FakeContainer)
    cases = partial_fake(
        Cases,
        image="img",
        work=tmp_path,
        python="3.12",
        passed=[],
        failed=[],
        tools_cache=None,
        k3s_download=False,
        shard=None,
    )
    case.run(cases)
    return cases, planned


@pytest.mark.parametrize(
    ("status", "refuses"),
    [(0, True), (1, False)],
    ids=["refused-but-exited-0", "failed-for-another-reason"],
)
def test_a_concurrent_run_records_each_item_and_prints_only_the_bad_one(
    monkeypatch, tmp_path, capsys, status, refuses
):
    cases, planned = _run(monkeypatch, tmp_path, ("red-nfpm", status, refuses))

    bad = planned["red-nfpm"].name
    err = capsys.readouterr().err
    failed = re.findall(r"^\[FAIL\] [^:]+: (.*?): ", err, re.MULTILINE)
    assert {
        "failed": cases.failed,
        "printed failures": failed,
        "passed": sorted(cases.passed),
        "printed passes": re.findall(r"^\[PASS\]", err, re.MULTILINE),
    } == {
        "failed": [bad],
        "printed failures": [bad],
        "passed": sorted(p.name for p in planned.values() if p.name != bad),
        "printed passes": [],
    }


@pytest.fixture(autouse=True)
def _no_docker(monkeypatch):
    """Refuse any real docker call, so a fake that missed a seam fails rather than boots."""

    def refuse(argv, **kwargs):
        raise AssertionError(f"a test ran a real command: {argv}")

    monkeypatch.setattr(subprocess, "run", refuse)
