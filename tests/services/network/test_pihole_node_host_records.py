"""Pi-hole answers for each host's own name, at that host's own address.

Nothing else on the LAN does. The cluster nodes also answer under the bare name, because
otel-sweep addresses its machines as `daniel-box` and `daniel-server`.

The template renders with the hosts' real `host_vars`, one address replaced at a time. A scan of
the template source cannot see two hosts' lookups swapped.

Run: uv run pytest tests/services/network/test_pihole_node_host_records.py
"""

from _k8s_render import render_role_template
from lib import yaml_fast
from lib.estate import host_vars
from lib.json_types import as_object

REQUIRED = ("daniel-box", "daniel-server")

# The Pis answer under `.lan` only.
HOSTS = ("daniel-pi0", "daniel-pi5", "daniel-box", "daniel-server")

# The Pi answers to both names while its hostname moves from one to the other.
SECOND_NAMES = {"daniel-pi0": ["daniel-pi.lan"]}

# Distinct per host so a record following the wrong host's entry reads as a crossed pairing.
SENTINELS = {host: f"203.0.113.{n}" for n, host in enumerate(HOSTS, start=1)}

CONFIGMAP = "configmap.yaml"


def host_records(conf: str) -> dict[str, str]:
    """name -> address for every name a `host-record=` line answers for.

    One directive may carry several names before the address.
    """
    records: dict[str, str] = {}
    for line in conf.splitlines():
        if line.strip().startswith("host-record="):
            *names, address = line.strip()[len("host-record=") :].split(",")
            records |= dict.fromkeys(names, address)
    return records


def rendered_records(moved: str, address: str) -> dict[str, str]:
    """The records Pi-hole's ConfigMap carries once `moved`'s `server_ip` is `address`."""
    hosts = {host: host_vars(host) for host in HOSTS}
    hosts[moved] = {**hosts[moved], "server_ip": address}
    text = render_role_template("pihole", CONFIGMAP, {"hosts": hosts})
    configmap: dict = as_object(yaml_fast.safe_load(text), CONFIGMAP)
    return host_records(configmap["data"]["02-wildcard.conf"])


def test_each_hosts_records_follow_that_hosts_own_inventory_entry():
    # A literal address keeps answering after a node moves, sending callers to whatever holds it;
    # move one host's `server_ip` and assert which records follow.
    for host in HOSTS:
        sentinel = SENTINELS[host]
        records = rendered_records(host, sentinel)
        own = [f"{host}.lan"] + ([host] if host in REQUIRED else [])
        own += SECOND_NAMES.get(host, [])
        for name in own:
            assert records.get(name) == sentinel, (
                f"{name} answers {records.get(name)!r} after {host}'s server_ip moved to "
                f"{sentinel} — its address is typed in, or taken from another host's entry"
            )
        crossed = {
            name: address
            for name, address in records.items()
            if address == sentinel and name not in own
        }
        assert not crossed, (
            f"{crossed} answer with {host}'s address — these records read "
            f"hostvars['{host}'].server_ip and should read their own host's"
        )
