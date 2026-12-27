"""The overlay guard's loader against stub `nft`, `ping` and `ip`, and the ruleset it ships.

The stubs share one directory: `loaded` exists while the table does, and `ping` reads the two lists
that say which nodes go silent. nft itself checks the ruleset on the host, in the unit's
ExecStartPre=.

Run: uv run pytest hosts/components/k3s-overlay-guard/tests/test_k3s_overlay_guard.py
"""

import re
from typing import Any

import pytest

from lib import yaml_fast
from lib.estate import host_vars, shared_vars
from lib.json_types import as_object
from lib.proc_testing import run, write_exec
from lib.repo_paths import REPO
from renderer.renderer_lib import host as host_mode

LOADER = REPO / "hosts/components/k3s-overlay-guard/files/k3s-overlay-guard"
RULESET = "/usr/lib/homelab/k3s-overlay-guard.nft"
PEER, OTHER = "192.0.2.10", "192.0.2.20"


class Node:
    """A node with two peers, whose stubs log to and read from `root`."""

    def __init__(self, root):
        self.root = root
        self.ruleset = root / "guard.nft"
        self.ruleset.write_text("ruleset one\n")
        self.silent_while_loaded = root / "silent-while-loaded"
        self.silent = root / "silent"
        self.silent_while_loaded.write_text("")
        self.silent.write_text("")
        (root / "state").mkdir()
        bin_ = root / "bin"
        write_exec(
            bin_ / "ip",
            f"printf '%s\\n' '10.0.0.0/24 via {PEER} onlink' '10.0.1.0/24 via {OTHER} onlink'",
        )
        write_exec(
            bin_ / "nft",
            f'case "$1" in -f) touch {root}/loaded ;; delete) rm {root}/loaded ;; esac',
        )
        write_exec(
            bin_ / "ping",
            f"for peer; do :; done\n"
            f'if grep -qxF "$peer" {self.silent}; then exit 1; fi\n'
            f"if [ -e {root}/loaded ]; then\n"
            f"  # A silent peer outside the ruleset's doing stays silent once the table is gone.\n"
            f'  if [ -e {root}/dies ]; then echo "$peer" >>{self.silent}; exit 1; fi\n'
            f'  if grep -qxF "$peer" {self.silent_while_loaded}; then exit 1; fi\n'
            f"fi",
        )

    @property
    def loaded(self) -> bool:
        return (self.root / "loaded").exists()

    def start(self):
        return run(
            [str(LOADER), str(self.ruleset)],
            env={"PATH": "/usr/bin:/bin", "STATE_DIRECTORY": str(self.root / "state")},
            stub_bin=self.root / "bin",
        )


@pytest.fixture
def node(tmp_path):
    return Node(tmp_path)


def test_a_ruleset_that_leaves_every_node_answering_stays_loaded(node):
    done = node.start()
    assert done.returncode == 0, done.stderr
    assert node.loaded
    assert f"{PEER} {OTHER}" in done.stdout


def test_a_ruleset_that_cuts_off_a_node_is_removed_and_refused_until_it_changes(node):
    node.silent_while_loaded.write_text(f"{OTHER}\n")
    done = node.start()
    assert done.returncode == 1
    assert f"{OTHER} stopped answering" in done.stderr
    assert not node.loaded

    # The next boot: no node is in reach yet, so only the record can refuse it.
    node.silent.write_text(f"{PEER}\n{OTHER}\n")
    assert node.start().returncode == 1
    assert not node.loaded

    node.silent.write_text("")
    node.silent_while_loaded.write_text("")
    node.ruleset.write_text("ruleset two\n")
    assert node.start().returncode == 0
    assert node.loaded


def test_a_node_that_was_already_silent_does_not_count(node):
    node.silent.write_text(f"{OTHER}\n")
    assert node.start().returncode == 0
    assert node.loaded


def test_a_node_that_goes_away_by_itself_keeps_the_ruleset(node):
    (node.root / "dies").touch()
    done = node.start()
    assert done.returncode == 0, done.stderr
    assert node.loaded
    assert "stayed silent without the ruleset too" in done.stdout


def k3s_nodes() -> list[str]:
    """Every host whose package joins it to the cluster."""
    nodes = []
    for path in (REPO / "hosts").glob("*/package.yml"):
        listed: Any = as_object(yaml_fast.safe_load(path.read_text()), str(path))
        if {"k3s-server", "k3s-agent"} & set(listed["components"]):
            nodes.append(path.parent.name)
    return sorted(nodes)


@pytest.fixture(scope="module", params=k3s_nodes())
def node_host(request):
    return request.param


@pytest.fixture(scope="module")
def package(node_host):
    return host_mode.render_host(node_host)


def test_the_k3s_nodes_are_found():
    assert {"daniel-box", "daniel-server", "daniel-pi5"} <= set(k3s_nodes())


def test_every_node_drops_the_cluster_ranges_on_its_physical_links_only(
    package, node_host
):
    text = package.files[RULESET][0].decode()
    statements = [ln for ln in text.splitlines() if ln and not ln.startswith("#")]
    assert all("ip k3s_overlay_guard" in ln for ln in statements)
    [rule] = [ln for ln in statements if ln.startswith("add rule")]
    links, ranges = (part.split(", ") for part in re.findall(r"\{ (.*?) \}", rule))
    node = host_vars(node_host)
    named = (node.get(key) for key in ("k3s_node_static_link", "k3s_node_wifi_link"))
    assert links == [f'"{link}"' for link in named if link]
    shared = shared_vars()
    assert ranges == [shared["k3s_pod_cidr"], shared["k3s_service_cidr"]]
    assert rule.endswith("counter drop")


def test_the_unit_starts_at_boot_and_restarts_on_a_changed_ruleset(package):
    unit = "homelab-k3s-overlay-guard.service"
    assert unit in package.enable_links()
    assert package.activations[RULESET] == f"try-restart:{unit}"
