"""The host list and the Pi's service list, read with no YAML or Jinja import.

WHY A MODULE WITH NO IMPORTS. Importing ``render_guard`` costs a ``jinja2`` and a ``yaml``
import, so a script that needs only a host name or the Pi's service list reads it here. This
module imports only the standard library and ``repo_paths``, the same reason ``repo_paths``
was split out of ``render_guard``. ``containers_list`` is parsed by
``lib.container_entry.parse_containers_list``, which ``render_guard.k8s_services`` calls.

Three host roles a script must name without parsing YAML: ``LANDING_HOST``, ``PI_HOST``
and ``K8S_HOST`` below. Each is a literal rather than a read of the inventory var that confers the
role, because this module imports no YAML loader. ``scripts/lib/tests/k8s/test_inventory_lists.py``
pins each literal to that var instead, so moving the role in the inventory fails a test rather
than leaving every script naming the old host.

A deliberately narrower host set filters ``host_names()`` rather than replacing it.
``fanout_lib/transport.HOSTS`` (the agent hosts) and ``kubectl.CLUSTER_NODES`` (which
``probe.py`` must answer without parsing Ansible, and which names a retired host) stay
where they are.
"""

from pathlib import Path


from lib.repo_paths import HOST_VARS

# The host that runs `land.sh`, the fan-out and the host-package builder.
LANDING_HOST = "daniel-box"
# The one host that runs no k3s.
PI_HOST = "daniel-pi0"
# The host whose vars.yml every k8s role renders with, `k8s_primary_node` in k8s/vars.yml. The same host as LANDING_HOST, but a different fact: moving the landing host would not move the
# cluster's primary node.
K8S_HOST = "daniel-box"
# The production k3s nodes: the hosts whose vars.yml sets `k3s_node_static_link`.
K8S_NODES = ("daniel-box", "daniel-server", "daniel-pi5")


def host_vars_file(host: str, host_vars: Path = HOST_VARS) -> Path:
    """`host`'s own vars file under the hosts directory `host_vars`: ``<host>/vars.yml``."""
    return host_vars / host / "vars.yml"


def host_names(host_vars: Path = HOST_VARS) -> tuple[str, ...]:
    """Every inventory host, sorted: one per ``<host>/vars.yml`` under `host_vars`.

    A ``_``-prefixed directory, such as ``_example``, is a template for a new host, not a host.
    A missing directory reads as no hosts.
    """
    return tuple(
        sorted(
            p.parent.name
            for p in host_vars.glob("*/vars.yml")
            if not p.parent.name.startswith("_")
        )
    )
