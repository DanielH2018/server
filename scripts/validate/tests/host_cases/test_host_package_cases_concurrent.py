"""The container cases' runner: it runs the case groups concurrently and still fails the leg.

Each test drives `host_package_cases.main()` with the case groups, `bootstrap_case` among them, replaced by stubs that
sleep instead of booting a container, so no Docker is needed. The runner must look the groups
up when `main()` runs, the three `Cases` methods on the instance and each `validate_lib` case
module's `run` on that module, and must run them in this process (threads, not
`multiprocessing`), so that a stub set here is the one it calls.

Run: uv run pytest scripts/validate/tests/host_cases/test_host_package_cases_concurrent.py
"""

import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from lib import yaml_fast
from lib.json_types import as_object
from lib.repo_paths import REPO
from validate import host_package_cases as cases
from validate.validate_lib import (
    bootstrap_age_case,
    bootstrap_case,
    bootstrap_repo_case,
    conffile_case,
    disarm_case,
    hold_case,
    node_package_case,
    node_units_case,
    repos_case,
    secrets_case,
)

METHODS = ("upgrade_path", "cold_install", "by_hand")
MODULES = {
    "disarm": disarm_case,
    "secrets_case": secrets_case,
    "conffile_case": conffile_case,
    "hold_case": hold_case,
    "repos_case": repos_case,
    "node_package_case": node_package_case,
    "node_units_case": node_units_case,
    "bootstrap_case": bootstrap_case,
    "bootstrap_repo_case": bootstrap_repo_case,
    "bootstrap_age_case": bootstrap_age_case,
}
NODE_GROUPS = frozenset(f"node_package_case-{host}" for host in node_package_case.NODES)
# `bootstrap_case` runs only under `--bootstrap` or `--k3s-download`.
GROUPS = (frozenset(METHODS) | frozenset(MODULES) | NODE_GROUPS) - {
    "bootstrap_case",
    "node_package_case",
}
SLEEP = 0.3


class Runs:
    """When each stubbed group started and ended."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.spans: dict[str, tuple[float, float]] = {}

    def max_overlap(self) -> int:
        """The most groups that were running at one moment."""
        edges = sorted(
            [(start, 1) for start, _ in self.spans.values()]
            + [(end, -1) for _, end in self.spans.values()]
        )
        running = peak = 0
        for _, step in edges:
            running += step
            peak = max(peak, running)
        return peak


def _stub(
    runs: Runs,
    name: str,
    fail: str | None,
    raise_in: str | None,
    no_verdict: str | None = None,
) -> Callable:
    label = name

    def body(target, host: str | None = None) -> None:
        name = label if host is None else f"{label}-{host}"
        start = time.monotonic()
        for line in range(3):
            print(f"stub-output {name} line {line}", file=cases.sys.stderr, flush=True)
            time.sleep(SLEEP / 3)
        with runs.lock:
            runs.spans[name] = (start, time.monotonic())
        if name == raise_in:
            raise RuntimeError(f"{name} broke outside a case")
        if name == fail:
            target.failed.append(name)
            print(f"[FAIL] stub: {name}: it was told to fail", file=cases.sys.stderr)
        elif name == no_verdict:
            target.no_verdict.append(name)
        else:
            target.passed.append(name)

    return body


def _run_main(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fail: str | None = None,
    raise_in: str | None = None,
    flags: tuple[str, ...] = (),
    no_verdict: str | None = None,
) -> tuple[Runs, int | BaseException]:
    runs = Runs()
    monkeypatch.setattr(cases.Cases, "_prepare", lambda self, render, debs: None)
    monkeypatch.setattr(cases, "box_address", lambda render: "10.0.0.215")
    for method in METHODS:
        monkeypatch.setattr(
            cases.Cases, method, _stub(runs, method, fail, raise_in, no_verdict)
        )
    for name, module in MODULES.items():
        monkeypatch.setattr(
            module, "run", _stub(runs, name, fail, raise_in, no_verdict)
        )
    argv = ["--image", "homelab-host-test:24.04", "--python", "3.12"]
    argv += ["--render", str(tmp_path / "render"), "--debs", str(tmp_path / "debs")]
    argv += ["--work", str(tmp_path / "work"), *flags]
    try:
        status: int | BaseException = cases.main(argv)
    except Exception as exc:
        status = exc
    return runs, status


def test_a_failing_case_fails_the_concurrent_leg(tmp_path, monkeypatch):
    runs, status = _run_main(tmp_path, monkeypatch, fail="cold_install")

    assert {
        "status": status,
        "ran": set(runs.spans),
        "concurrent": runs.max_overlap() >= 2,
    } == {"status": 1, "ran": GROUPS, "concurrent": True}


def test_a_case_with_no_verdict_passes_the_leg_and_is_counted_last(
    tmp_path, monkeypatch, capfd
):
    _, status = _run_main(tmp_path, monkeypatch, no_verdict="bootstrap_age_case")

    last = capfd.readouterr().err.splitlines()[-1]
    assert (status, last) == (
        0,
        "[NO VERDICT] 1 no verdict, 13 passed; --all to list the passes: ['bootstrap_age_case']",
    )


def test_a_group_that_raises_fails_the_leg_and_the_rest_still_run(
    tmp_path, monkeypatch
):
    runs, status = _run_main(tmp_path, monkeypatch, raise_in="disarm")

    assert {
        "status": status,
        "ran": set(runs.spans),
        "concurrent": runs.max_overlap() >= 2,
    } == {"status": 1, "ran": GROUPS, "concurrent": True}


def test_the_bootstrap_flag_runs_only_the_bootstrap_group(tmp_path, monkeypatch):
    runs, status = _run_main(tmp_path, monkeypatch, flags=("--bootstrap",))

    assert {"status": status, "ran": set(runs.spans)} == {
        "status": 0,
        "ran": {"bootstrap_case"},
    }


def test_the_k3s_download_flag_runs_only_the_bootstrap_group(tmp_path, monkeypatch):
    runs, status = _run_main(tmp_path, monkeypatch, flags=("--k3s-download",))

    assert {"status": status, "ran": set(runs.spans)} == {
        "status": 0,
        "ran": {"bootstrap_case"},
    }


def _ci_shards() -> list[str]:
    workflow: dict = as_object(
        yaml_fast.safe_load((REPO / ".github/workflows/ci.yml").read_text()), "ci.yml"
    )
    legs = workflow["jobs"]["host_packages"]["strategy"]["matrix"]["include"]
    return [leg["shard"] for leg in legs]


def test_cis_shards_split_the_groups_and_keep_each_node_off_the_long_ones(
    tmp_path, monkeypatch
):
    statuses, ran = [], []
    for shard in _ci_shards():
        runs, status = _run_main(
            tmp_path / shard[0], monkeypatch, flags=("--shard", shard)
        )
        statuses.append(status)
        ran.append(set(runs.spans))

    long_groups = NODE_GROUPS | {"by_hand"}
    assert {
        "statuses": set(statuses),
        "dealt": sorted(name for names in ran for name in names),
        "long groups per shard": [len(long_groups & names) for names in ran],
        "beside a node": [
            names & {"by_hand", "disarm", "upgrade_path"}
            for names in ran
            if names & NODE_GROUPS
        ],
    } == {
        "statuses": {0},
        "dealt": sorted(GROUPS),
        "long groups per shard": [1, 1, 1, 1],
        "beside a node": [set(), set(), set()],
    }
