"""The `updater-poll` component: a host starts its updater when the builder publishes.

The render tests hold the paths, the enable links and each host's interval. The script runs
against stub `curl`, `dpkg-query`, `systemctl` and `hostname`, with the real `dpkg` comparing
versions and the real `homelab.sources` that homelab-updater ships.

Run: uv run pytest hosts/lib/tests/components/test_updater_poll_component.py
"""

import gzip
import os
import re
from pathlib import Path

import pytest

from lib.proc_testing import fake_bin, run, write_exec
from renderer.renderer_lib import host as host_mode

SCRIPT = "/usr/lib/homelab/homelab-updater-poll"
UNITS = "/usr/lib/systemd/system"
SOURCES = "/etc/apt/sources.list.d/homelab.sources"
HOST_PKG = "homelab-daniel-server"
INSTALLED = "0.6721+g11375cb8d4e9"
NEWER = "0.6730+gaaaaaaaaaaaa"
NEWEST = "0.6740+gdddddddddddd"
OLDER = "0.6700+gbbbbbbbbbbbb"
INTERVALS = {"daniel-box": "1min", "daniel-server": "1min", "daniel-pi": "15min"}


@pytest.fixture(scope="module")
def packages() -> dict[str, host_mode.Package]:
    return {name: host_mode.render_host(name) for name in INTERVALS}


def _text(package: host_mode.Package, dst: str) -> str:
    return package.files[dst][0].decode()


@pytest.mark.parametrize("name", INTERVALS)
def test_each_host_ships_the_script_and_links_the_timer(packages, name):
    package = packages[name]
    assert package.files[SCRIPT][1] == 0o755
    assert {
        f"{UNITS}/homelab-updater-poll.{kind}" for kind in ("service", "timer")
    } <= set(package.files)
    assert "homelab-updater-poll.timer" in package.enable_links()
    # The updater's own timer stays armed as the fallback.
    assert "homelab-updater.timer" in package.enable_links()


@pytest.mark.parametrize(("name", "interval"), INTERVALS.items())
def test_the_timer_fires_at_the_hosts_interval(packages, name, interval):
    timer = _text(packages[name], f"{UNITS}/homelab-updater-poll.timer")
    assert f"OnUnitActiveSec={interval}\n" in timer
    # systemd's default accuracy of one minute would let a one-minute timer fire every two.
    assert "AccuracySec=5s\n" in timer
    assert "Unit=" not in timer


def test_the_service_runs_the_script_and_keeps_its_state_directory(packages):
    unit = _text(packages["daniel-server"], f"{UNITS}/homelab-updater-poll.service")
    assert f"ExecStart={SCRIPT}\n" in unit
    assert "StateDirectory=homelab-updater-poll\n" in unit
    assert "LoadCredential" not in unit


# ioprio class numbers, as `ionice -c` takes them: a lower number is served first.
IO_CLASSES = {"realtime": 1, "best-effort": 2, "idle": 3}


@pytest.mark.parametrize(
    "unit", ["homelab-updater-poll.service", "homelab-updater.service"]
)
def test_the_updater_units_outrank_the_aide_scans_io_class(packages, unit):
    """An idle-class AIDE scan must not hold the idle-class updater's apt steps in D state."""
    box = packages["daniel-box"]
    source = (
        box
        if unit.startswith("homelab-updater-poll")
        else host_mode.render_package("homelab-updater")
    )
    (unit_class,) = re.findall(
        r"^IOSchedulingClass=(\S+)$", _text(source, f"{UNITS}/{unit}"), re.M
    )
    (aide_class,) = re.findall(
        r"ionice -c(\d) \S*/aide ", _text(box, "/usr/lib/homelab/aide-check")
    )
    assert IO_CLASSES[unit_class] < int(aide_class)


class Host:
    """A stubbed daniel-server under a temporary root, with the script ready to run."""

    def __init__(self, root: Path, package: host_mode.Package):
        self.root = root
        sources = root / SOURCES.lstrip("/")
        sources.parent.mkdir(parents=True)
        sources.write_bytes(
            host_mode.render_package("homelab-updater").files[SOURCES][0]
        )
        self.index = root / "index.gz"
        self.publishes = 0
        self.calls = root / "systemctl.calls"
        self.requests = root / "curl.requests"
        self.dpkg = root / "dpkg.installed"
        self.installs((HOST_PKG, INSTALLED))
        self.masked = root / "masked"
        self.active = root / "active"
        self.active.write_text("")
        self.dpkg_calls = root / "dpkg.calls"
        self.script = write_exec(
            root / "homelab-updater-poll", package.files[SCRIPT][0].decode()
        )
        self.bin = fake_bin(
            root / "bin",
            hostname="echo daniel-server\n",
            dpkg=f'echo "$*" >>{self.dpkg_calls}\nexec /usr/bin/dpkg "$@"\n',
            # Answers 304 and writes nothing, as curl does, when the index is no newer than the
            # --time-cond file. `cp -p` keeps the date --remote-time would set.
            curl=(
                'out=""; url=""; since=""\n'
                "while [ $# -gt 0 ]; do case $1 in\n"
                "  -o) out=$2; shift ;; --time-cond) since=$2; shift ;; http*) url=$1 ;;\n"
                "esac; shift; done\n"
                f"[ -e {self.index} ] || exit 22\n"
                f'if [ -n "$since" ] && ! [ {self.index} -nt "$since" ]; then status=304\n'
                f'else status=200; cp -p {self.index} "$out"; fi\n'
                f'echo "$status $url" >>{self.requests}\n'
                'printf %s "$status"\n'
            ),
            **{
                "dpkg-query": f"[ -s {self.dpkg} ] || exit 1\nsed 's/^/installed /' {self.dpkg}\n",
                "systemctl": (
                    f'echo "$*" >>{self.calls}\n'
                    "for unit; do :; done\n"
                    "case $1 in\n"
                    f"  is-enabled) [ -e {self.masked} ] && echo masked || echo enabled ;;\n"
                    # A unit in `active` is a running oneshot: is-active exits 3 for it.
                    f'  show) grep -qx "$unit" {self.active} && echo activating || echo inactive ;;\n'
                    f'  is-active) grep -qx "$unit" {self.active} && echo activating; exit 3 ;;\n'
                    "esac\n"
                ),
            },
        )

    def installs(self, *rows: tuple[str, str], status: str = "installed") -> None:
        """Make dpkg hold `rows`, each a package and its version, in `status`."""
        self.dpkg.write_text("".join(f"{status} {name} {v}\n" for name, v in rows))

    def publish(self, *versions: str, shared: tuple[tuple[str, str], ...] = ()) -> None:
        """Publish an index of the host package at `versions` and the `shared` rows."""
        rows = [
            ("homelab-daniel-box", "9.9999+gcccccccccccc"),
            *((HOST_PKG, v) for v in versions),
            *shared,
        ]
        stanzas = "".join(
            f"Package: {name}\nVersion: {version}\nArchitecture: amd64\n\n"
            for name, version in rows
        )
        self.index.write_bytes(gzip.compress(stanzas.encode()))
        self.publishes += 1
        os.utime(self.index, (self.publishes, self.publishes))

    def poll(self):
        result = run(
            [str(self.script)],
            env={**os.environ, "HOMELAB_ROOT": str(self.root)},
            stub_bin=self.bin,
        )
        assert result.returncode == 0 or not self.index.exists(), result.stderr
        return result

    def statuses(self) -> list[str]:
        return [line.split()[0] for line in self.requests.read_text().splitlines()]

    def compares(self) -> int:
        if not self.dpkg_calls.exists():
            return 0
        calls = self.dpkg_calls.read_text().splitlines()
        return sum(call.startswith("--compare-versions ") for call in calls)

    def starts(self) -> int:
        if not self.calls.exists():
            return 0
        return (
            self.calls.read_text()
            .splitlines()
            .count("start --no-block homelab-updater.service")
        )


@pytest.fixture
def host(tmp_path, packages) -> Host:
    return Host(tmp_path, packages["daniel-server"])


def test_a_newer_publish_starts_the_updater_once(host):
    host.publish(OLDER, NEWER, INSTALLED)
    first = host.poll()
    assert host.starts() == 1
    assert f"{HOST_PKG} {NEWER} over {INSTALLED}" in first.stderr
    # A failed or held run leaves the old version installed, and only the updater's timer retries it.
    again = host.poll()
    assert host.starts() == 1
    assert again.stderr == ""


def test_a_publish_after_a_failed_run_starts_the_updater_again(host):
    host.publish(NEWER)
    host.poll()
    host.publish(NEWER, NEWEST)
    host.poll()
    assert host.starts() == 2


def test_the_index_is_read_from_the_source_apt_reads(host):
    host.publish(NEWER)
    host.poll()
    (request,) = host.requests.read_text().splitlines()
    url = request.split()[1]
    assert url.startswith("http://") and ":8791/dists/homelab/main/binary-" in url
    assert url.endswith("/Packages.gz")


@pytest.mark.parametrize("published", [INSTALLED, OLDER])
def test_an_equal_or_older_publish_starts_nothing_and_logs_nothing(host, published):
    host.publish(published)
    assert host.poll().stderr == ""
    assert host.starts() == 0


def test_an_unchanged_index_is_not_downloaded_again_and_a_changed_one_is(host):
    host.publish(INSTALLED)
    host.poll()
    host.poll()
    assert host.statuses() == ["200", "304"]
    host.publish(INSTALLED, NEWER)
    host.poll()
    assert host.statuses() == ["200", "304", "200"]
    assert host.starts() == 1


def test_a_missing_host_package_starts_the_updater(host):
    host.installs()
    host.publish(NEWER)
    host.poll()
    assert host.starts() == 1


def test_a_newer_shared_package_starts_the_updater_once(host):
    host.installs((HOST_PKG, INSTALLED), ("homelab-tools", OLDER))
    host.publish(INSTALLED, shared=(("homelab-tools", NEWER),))
    host.poll()
    host.poll()
    assert host.starts() == 1


def test_a_newer_package_the_host_removed_starts_nothing(host):
    host.installs(("homelab-tools", OLDER), status="config-files")
    with host.dpkg.open("a") as rows:
        rows.write(f"installed {HOST_PKG} {INSTALLED}\n")
    host.publish(INSTALLED, shared=(("homelab-tools", NEWER),))
    host.poll()
    assert host.starts() == 0


def test_a_masked_updater_timer_skips_until_it_is_unmasked_and_is_logged_once(host):
    host.publish(NEWER)
    host.masked.write_text("")
    assert "masked" in host.poll().stderr
    assert host.poll().stderr == ""
    assert host.starts() == 0
    # The index is unchanged, so the retry rests on the versions the first poll kept.
    host.masked.unlink()
    host.poll()
    assert host.statuses() == ["200", "304", "304"]
    assert host.starts() == 1


@pytest.mark.parametrize(
    "unit",
    [
        "homelab-docker-engine.service",
        "homelab-updater.service",
        "homelab-reconcile.service",
        "homelab-reconcile-wait.service",
        "apt-daily-upgrade.service",
    ],
)
def test_a_busy_unit_skips_without_recording(host, unit):
    host.publish(NEWER)
    host.active.write_text(f"{unit}\n")
    assert f"{unit} is activating" in host.poll().stderr
    assert host.starts() == 0
    host.active.write_text("")
    host.poll()
    assert host.starts() == 1


def test_a_failed_fetch_exits_1_and_starts_nothing(host):
    result = host.poll()
    assert result.returncode == 1
    assert "could not fetch" in result.stderr
    assert host.starts() == 0


def test_many_published_versions_cost_a_handful_of_dpkg_compares(host):
    """An index of 134 versions of the host package must not cost one dpkg fork each."""
    host.installs((HOST_PKG, "0.149+g000000000095"))
    # The highest sits in the middle, so neither the first nor the last row wins.
    host.publish(*(f"0.{n}+g{n:012x}" for n in (*range(1, 75), 150, *range(75, 150))))
    assert "0.150+g000000000096 over" in host.poll().stderr
    assert host.compares() <= 2


def test_a_version_the_builder_count_cannot_rank_is_still_compared(host):
    host.publish(OLDER, "1.0")
    assert f"{HOST_PKG} 1.0 over" in host.poll().stderr
    assert host.starts() == 1
