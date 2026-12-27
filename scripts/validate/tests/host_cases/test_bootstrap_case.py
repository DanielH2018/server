"""The bootstrap container cases' verdicts and kit, without a container (H7.15a).

The cases themselves run only in CI's `host_packages` job, which has Docker. This holds what
they read from the script, what they decide from a container's output, and that the job runs
every shard of them.

Run: uv run pytest scripts/validate/tests/host_cases/test_bootstrap_case.py
"""

from _helpers import partial_fake
from validate.host_package_cases import Cases
import subprocess
import time

import pytest
from lib import yaml_fast
from lib.json_types import as_object
from lib.repo_paths import REPO
from validate.validate_lib import bootstrap_case as case
from validate.validate_lib import bootstrap_repo_case as repo_case
from validate.validate_lib import fixture_host_case as fixture_case
from validate.validate_lib.host_container import Container, uid_problems

SCRIPT = case.SCRIPT.read_text()
DEBS = (
    "/tmp/w/debs/homelab-tools_0.1+gabc_amd64.deb"
    " /tmp/w/debs/homelab-updater_0.1+gabc_all.deb"
    " /tmp/w/debs/homelab-daniel-box_0.1+gabc_all.deb"
)
CALLS = f"update -o Dir::Etc::sourceparts=/tmp/w/sources.list.d\ninstall -y {DEBS}\n"
SIMULATION = "".join(
    f"Inst {package} (0.1+gabc local-deb [all])\n"
    for package in ("homelab-tools", "homelab-updater", "homelab-daniel-box")
)


@pytest.fixture
def plan(tmp_path) -> list[case.Planned]:
    """Every bootstrap case, planned over a green kit that holds a stand-in k3s."""
    green = tmp_path / "bootstrap-kit" / "green"
    green.mkdir(parents=True)
    (green / "k3s").write_text("k3s")
    return case.plan(tmp_path, green)


@pytest.fixture
def gating(plan) -> list[case.Planned]:
    return case.selected(plan, k3s_download=False)


def test_the_plan_runs_every_host_online_then_offline_with_three_reds(gating):
    online = [p for p in gating if p.kit is None]
    assert {"daniel-box", "daniel-server", "daniel-pi0"} <= {p.host for p in online}
    assert [p.host for p in online] == case.script_value(SCRIPT, "HOSTS").split()
    assert all(p.refusal is None and p.seed is not None for p in online)

    offline = [p for p in gating if p.kit is not None]
    # A seeded offline run passes although the script no longer reads the kit's own cache.
    assert [p.name for p in offline if p.seed is not None] == []
    assert {(p.host, p.clone) for p in offline if p.refusal is None} == {
        ("daniel-box", "green"),
        (fixture_case.FIXTURE_HOST, "fixture-host"),
    }
    k3s, nfpm, depends = (p for p in offline if p.refusal is not None)
    assert k3s.kit is not None and not (k3s.kit / "k3s").exists()
    assert k3s.refusal == "the offline kit has no k3s"
    assert "nfpm" in str(nfpm.refusal)
    assert str(nfpm.refusal).endswith("does not match its pinned sha256")
    assert (depends.clone, depends.refusal, depends.apt_says) == (
        "red-depends",
        case.INSTALL_REFUSED,
        "Depends: homelab-daniel-server",
    )


K3S_RELEASE = "https://github.com/k3s-io/k3s/releases/download/" + case.script_value(
    SCRIPT, "K3S_VERSION"
).replace("+", "%2B")
# The lines the pinned install.sh prints with a download, and with INSTALL_K3S_SKIP_DOWNLOAD set.
K3S_DOWNLOADED = (
    f"{case.ANCHOR_ACCEPTS}\n"
    f"[INFO]  Downloading hash {K3S_RELEASE}/sha256sum-amd64.txt\n"
    f"[INFO]  Downloading binary {K3S_RELEASE}/k3s\n"
    "[INFO]  Verifying binary download\n"
)
K3S_SKIPPED = (
    f"{case.ANCHOR_ACCEPTS}\n"
    "[INFO]  Skipping k3s download and verify\n"
    "[INFO]  Skipping installation of SELinux RPM\n"
)


def test_one_cluster_node_case_requires_install_sh_s_binary_download(plan):
    def accepts(item: case.Planned, stdout: str) -> bool:
        return not case.output_problems(0, stdout, "", item.marker or "", item.absent)

    assert [
        item.label
        for item in plan
        if item.host in case.UNITS and item.kit is None
        if accepts(item, K3S_DOWNLOADED) and not accepts(item, K3S_SKIPPED)
    ] == ["k3s-download"]


def test_the_k3s_download_run_takes_only_the_unseeded_daniel_box_case(plan, tmp_path):
    (download,) = case.selected(plan, k3s_download=True)

    assert (download.label, download.host, download.kit) == (
        "k3s-download",
        "daniel-box",
        None,
    )
    assert download.seed == tmp_path / "bootstrap-kit" / "green" / "tools-cache"


@pytest.mark.parametrize("count", [2, 3])
def test_the_shards_split_the_builds_evenly_and_cover_the_plan_once(gating, count):
    shards = [case.shard(gating, k, count) for k in range(1, count + 1)]

    assert {p.label for p in gating if not p.builds} == {"red-k3s", "red-nfpm"}
    builds = [sum(p.builds for p in s) for s in shards]
    assert max(builds) - min(builds) <= 1, builds
    dealt = [p.label for s in shards for p in s]
    assert sorted(dealt) == sorted(p.label for p in gating)
    assert all(s == [p for p in gating if p in s] for s in shards)


def test_each_release_runs_every_bootstrap_shard_in_ci():
    workflow: dict = as_object(
        yaml_fast.safe_load((REPO / ".github/workflows/ci.yml").read_text()), "ci.yml"
    )
    legs = workflow["jobs"]["host_packages_bootstrap"]["strategy"]["matrix"]["include"]
    shards: dict[str, list[str]] = {}
    for leg in legs:
        shards.setdefault(leg["release"], []).append(leg["shard"])

    assert shards, "host_packages_bootstrap runs no release"
    for release, run in shards.items():
        every = [f"{k}/{len(run)}" for k in range(1, len(run) + 1)]
        assert sorted(run) == every, release


def _unit_state_run(monkeypatch, tmp_path, host, answers):
    """A Bootstrap for `host` whose container answers `systemctl show` from `answers`."""
    cases = partial_fake(Cases, image="img", work=tmp_path, python="3.12")
    run = case.Bootstrap(cases, host, tmp_path, None, "unit")

    def ok(command):
        if not command.startswith("systemctl show"):
            return ""
        prop, unit = command.split()[-2:]
        return answers[prop] if unit == case.UNITS.get(host) else "not-found"

    monkeypatch.setattr(run.container, "ok", ok)
    return run


LEFT_STOPPED = {
    "LoadState": "loaded",
    "UnitFileState": "disabled",
    "ActiveState": "inactive",
}


@pytest.mark.parametrize("host", case.UNITS)
def test_a_node_whose_k3s_unit_is_left_disabled_and_stopped_is_clean(
    monkeypatch, tmp_path, host
):
    run = _unit_state_run(monkeypatch, tmp_path, host, LEFT_STOPPED)

    assert run.unit_problems() == []


@pytest.mark.parametrize(
    ("prop", "value"), [("UnitFileState", "enabled"), ("ActiveState", "active")]
)
def test_a_node_whose_k3s_unit_is_enabled_or_running_is_flagged(
    monkeypatch, tmp_path, prop, value
):
    run = _unit_state_run(
        monkeypatch, tmp_path, "daniel-server", LEFT_STOPPED | {prop: value}
    )

    assert run.unit_problems() == [
        f"k3s-agent.service's {prop} is {value}, not {LEFT_STOPPED[prop]}"
    ]


PI_PASSWD = (
    "ubuntu:x:1000:1000::/home/ubuntu:/bin/bash\n"
    "node_exporter:x:904:904::/home/node_exporter:/usr/sbin/nologin\n"
)


def _baseline_run(monkeypatch, tmp_path, passwd: str):
    run = case.Bootstrap(
        partial_fake(Cases, image="img", work=tmp_path, python="3.12"),
        "daniel-pi0",
        tmp_path,
        None,
        "pi",
    )
    answers = {
        "id -nG ubuntu": "ubuntu ssh-users",
        "getent passwd": passwd,
        "systemctl is-enabled networkd-dispatcher.service || true": "masked",
    }
    monkeypatch.setattr(run.container, "ok", answers.__getitem__)
    monkeypatch.setattr(
        run.container, "read", lambda path: "/swapfile none swap sw 0 0\n"
    )
    return run


def test_a_guest_whose_declared_users_hold_their_uids_is_clean(monkeypatch, tmp_path):
    assert _baseline_run(monkeypatch, tmp_path, PI_PASSWD).baseline_problems() == []


def test_a_declared_user_left_at_another_uid_after_step_5_is_flagged(
    monkeypatch, tmp_path
):
    run = _baseline_run(monkeypatch, tmp_path, PI_PASSWD.replace(":904:", ":999:"))

    assert run.baseline_problems() == [
        "node_exporter has uid:gid 999:904, not the declared 904:904"
    ]


def test_a_declared_user_step_5_never_created_is_flagged():
    assert uid_problems(
        'u claude 900:985 "Claude agent" /var/lib/claude /bin/bash\n', ""
    ) == ["claude has uid:gid none, not the declared 900:985"]


def test_a_green_run_that_prints_its_marker_and_exits_0_is_clean():
    assert case.output_problems(0, case.UNCHECKED, "", case.UNCHECKED, None) == []


def test_an_offline_run_that_called_the_anchor_is_flagged():
    stdout = f"{case.ANCHOR_ACCEPTS} abc\n{case.UNCHECKED}\n"
    assert case.output_problems(0, stdout, "", case.UNCHECKED, case.ANCHOR_ACCEPTS) == [
        f"the output holds {case.ANCHOR_ACCEPTS!r}"
    ]
    (problem,) = case.output_problems(1, case.UNCHECKED, "boom", case.UNCHECKED, None)
    assert problem.startswith("the script exited 1")


def test_a_run_that_printed_the_agents_token_is_flagged():
    stderr = "+ K3S_TOKEN=bootstrap-case-token\n"
    assert case.output_problems(0, case.UNCHECKED, stderr, case.UNCHECKED, None) == [
        "the output holds the agent's token"
    ]


def test_one_install_of_the_three_debs_that_apt_simulates_is_clean():
    assert case.apt_problems("daniel-box", CALLS, SIMULATION) == []


def test_an_install_apt_did_not_simulate_is_flagged():
    stdout = SIMULATION.replace("Inst homelab-daniel-box", "Conf homelab-daniel-box")
    assert case.apt_problems("daniel-box", CALLS, stdout) == [
        "apt's simulation installs no homelab-daniel-box"
    ]


def test_an_install_of_another_hosts_package_or_a_second_install_is_flagged():
    other = case.apt_problems("daniel-pi0", CALLS, SIMULATION)
    assert other[0].startswith("the install named")
    assert "apt's simulation installs no homelab-daniel-pi0" in other
    (twice,) = case.apt_problems(
        "daniel-box", CALLS + f"install -y {DEBS}\n", SIMULATION
    )
    assert twice.startswith("apt-get ran 2 installs")
    (none,) = case.apt_problems("daniel-box", "", SIMULATION)
    assert none.startswith("apt-get ran 0 installs")


def test_a_container_boots_with_the_hostname_network_and_mounts_it_is_given(
    monkeypatch, tmp_path
):
    runs = []

    def fake_run(argv, **kwargs):
        if argv[1] != "run":
            return subprocess.CompletedProcess(argv, 0)
        runs.append(argv)
        raise subprocess.SubprocessError("stop after docker run")

    monkeypatch.setattr(subprocess, "run", fake_run)
    named = Container("img", "c", tmp_path, "daniel-box", ("/a:/b:ro",), "none")
    for container in (named, Container("img", "c", tmp_path)):
        with pytest.raises(subprocess.SubprocessError):
            container.boot("3.12")
    named_run, default_run = runs
    assert named_run[named_run.index("--hostname") + 1] == "daniel-box"
    assert named_run[named_run.index("--network") + 1] == "none"
    assert "/a:/b:ro" in named_run
    assert default_run[default_run.index("--hostname") + 1] == "daniel-pi0"
    assert "--network" not in default_run


def test_a_boot_that_reads_offline_before_systemd_starts_waits_for_it(
    monkeypatch, tmp_path
):
    answers = iter(["offline\n", "", "running\n", "Python 3.12.3\n"])

    def fake_sh(self, command, **kwargs):
        return subprocess.CompletedProcess(command, 0, next(answers), "")

    monkeypatch.setattr(
        subprocess,
        "run",
        lambda argv, **kwargs: subprocess.CompletedProcess(argv, 0, "", ""),
    )
    monkeypatch.setattr(Container, "sh", fake_sh)
    monkeypatch.setattr(time, "sleep", lambda seconds: None)

    Container("img", "c", tmp_path).boot("3.12")


def test_an_online_run_mounts_its_seed_and_names_it_to_the_script(
    monkeypatch, tmp_path
):
    commands = []

    def fake_sh(self, command, timeout=None):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(Container, "boot", lambda self, python: None)
    monkeypatch.setattr(Container, "ok", lambda self, command: "")
    monkeypatch.setattr(Container, "sh", fake_sh)
    cases = partial_fake(Cases, image="img", work=tmp_path, python="3.12")
    seed = tmp_path / "seed"

    run = case.Bootstrap(cases, "daniel-box", tmp_path, None, "box", seed)
    run.run()

    assert f"{seed}:{case.TOOLS_SEED}:ro" in run.container.mounts
    assert commands[-1].endswith(
        f"--local-build /srv/clone --tools-seed {case.TOOLS_SEED}"
    )


REPO_CALLS = (
    "update --error-on=any -o Dir::Etc::sourcelist=sources.list.d/homelab.sources"
    " -o Dir::Etc::sourceparts=- -o APT::Get::List-Cleanup=0\n"
    "install -y homelab-tools\n"
    "install -y --no-install-recommends homelab-updater homelab-daniel-pi0\n"
)
REPO_SIMULATION = (
    "".join(
        f"Inst {package} (0.1+gabc homelab:homelab [all])\n"
        for package in ("homelab-tools", "homelab-updater", "homelab-daniel-pi0")
    )
    + "Inst log2ram (1.7.2+ds-1build1 Ubuntu:26.04/resolute [all])\n"
)


def test_a_repository_install_of_the_three_packages_by_name_is_clean():
    assert repo_case.apt_problems("daniel-pi0", REPO_CALLS, REPO_SIMULATION) == []


def test_a_pi_whose_simulation_installs_no_log2ram_is_flagged():
    without = REPO_SIMULATION.replace("Inst log2ram ", "Inst other ")

    assert repo_case.apt_problems("daniel-pi0", REPO_CALLS, without) == [
        "apt's simulation installs no log2ram"
    ]


def test_a_repository_install_that_missed_the_homelab_update_or_a_package_is_flagged():
    unchecked = REPO_CALLS.replace("--error-on=any ", "")
    (problem,) = repo_case.apt_problems("daniel-pi0", unchecked, REPO_SIMULATION)
    assert problem.startswith("apt-get ran updates")
    every_source = REPO_CALLS.replace(
        "sourcelist=sources.list.d/homelab.sources", "x=y"
    )
    (problem,) = repo_case.apt_problems("daniel-pi0", every_source, REPO_SIMULATION)
    assert "does not read homelab.sources alone" in problem
    other_host = repo_case.apt_problems("daniel-box", REPO_CALLS, REPO_SIMULATION)
    assert other_host[0].startswith("apt-get ran installs")
    assert "apt's simulation installs no homelab-daniel-box" in other_host
