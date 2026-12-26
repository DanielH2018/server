"""The build job's tools cache reaches the bootstrap cases, from the arguments to the container.

A broken link here stays green in CI, because `fetch` and `download_tool` fall back to a
download, so each link has its own check.

Run: uv run pytest scripts/validate/tests/host_cases/test_bootstrap_seed_wiring.py
"""

from _helpers import partial_fake
from validate.host_package_cases import Cases

from validate.validate_lib import bootstrap_case as case


def test_each_online_case_mounts_the_seed_and_no_offline_case_does(tmp_path):
    green = tmp_path / "bootstrap-kit" / "green"
    green.mkdir(parents=True)
    (green / "k3s").write_text("k3s")
    seed_mount = f"{tmp_path / case.SEED_DIR}:{case.TOOLS_SEED}:ro"
    cases = partial_fake(Cases, image="img", work=tmp_path, python="3.12")
    clones = {"green": tmp_path, "red-depends": tmp_path, "fixture-host": tmp_path}

    planned = case.plan(tmp_path, green)
    seeded = {
        item.host
        for item in planned
        if seed_mount in case.bootstrap_for(cases, item, clones).container.mounts
        and item.kit is None
    }
    offline_seeded = [
        item.name
        for item in planned
        if item.kit is not None
        and seed_mount in case.bootstrap_for(cases, item, clones).container.mounts
    ]

    assert seeded == set(case.script_value(case.SCRIPT.read_text(), "HOSTS").split())
    assert offline_seeded == []
