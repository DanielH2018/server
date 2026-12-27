"""`lib.inventory_lists`: the host list.

Run: uv run pytest scripts/lib/tests/k8s/test_inventory_lists.py
"""

import sys


from lib.inventory_lists import (
    K8S_HOST,
    K8S_NODES,
    host_names,
    host_vars_file,
)
from lib.proc_testing import run
from lib.estate import REPO_INVENTORY, Estate, Inventory, shared_vars
from lib.repo_paths import SCRIPTS

import k3s_gates


def test_host_names_lists_the_sorted_host_vars_stems_and_skips_a_template(tmp_path):
    for name in ("daniel-server", "daniel-box", "_example"):
        host_vars_file(name, tmp_path).parent.mkdir()
        host_vars_file(name, tmp_path).write_text("x: 1\n")
    (tmp_path / "notes.txt").write_text("not a host\n")
    (tmp_path / "no-vars").mkdir()
    assert host_names(tmp_path) == ("daniel-box", "daniel-server")


def test_the_real_inventory_declares_the_three_hosts():
    """Non-vacuity against ground truth: the derived tuples elsewhere read this list."""
    assert set(host_names()) >= {"daniel-box", "daniel-server", "daniel-pi0"}


def test_k8s_nodes_are_the_hosts_that_set_a_k3s_node_link():
    estate = Estate(REPO_INVENTORY)
    linked = [h for h in estate.hosts() if "k3s_node_static_link" in estate.own_vars(h)]
    assert sorted(K8S_NODES) == sorted(linked)
    # k3s_gates ships to hosts, where `lib.inventory_lists` is absent, so it names them itself.
    # A tainted node holds no Longhorn replica, so it never holds back an upgrade or a restart.
    untainted = [h for h in linked if "k3s_agent_node_taints" not in estate.own_vars(h)]
    assert sorted(k3s_gates.NODES) == sorted(untainted)


def hosts_declaring_k8s(inventory: Inventory = REPO_INVENTORY) -> tuple[str, ...]:
    """The inventory hosts whose host_vars carry a top-level ``containers_list`` key."""
    estate = Estate(inventory)
    return tuple(
        name for name in estate.hosts() if "containers_list" in estate.own_vars(name)
    )


def test_k8s_host_is_the_primary_node_and_no_host_vars_declares_a_containers_list():
    group = shared_vars()
    assert group["k8s_primary_node"] == K8S_HOST
    assert hosts_declaring_k8s() == ()


def test_a_host_vars_file_declaring_a_containers_list_breaks_the_pin(tmp_path):
    for name, item in (("daniel-box", "a"), ("daniel-pi0", "b")):
        host_vars_file(name, tmp_path).parent.mkdir()
        host_vars_file(name, tmp_path).write_text(
            f"containers_list:\n  - name: {item}\n"
        )
    assert hosts_declaring_k8s(Inventory(host_vars=tmp_path)) == (
        "daniel-box",
        "daniel-pi0",
    )


def test_importing_it_loads_neither_yaml_nor_jinja2():
    """The reason the module exists: a reader that needs only this must not pay for those."""
    probe = (
        f"import sys; sys.path.insert(0, {str(SCRIPTS)!r}); import lib.inventory_lists; "
        "print(sorted(m for m in ('yaml', 'jinja2') if m in sys.modules))"
    )
    out = run([sys.executable, "-c", probe], check=True)
    assert out.stdout.strip() == "[]"
