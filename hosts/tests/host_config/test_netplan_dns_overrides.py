"""Guard: the netplan DNS template must suppress DHCPv4, DHCPv6 AND router-advertisement DNS.

A leftover resolver pushes the node's resolv.conf past Kubernetes' cap of 3 nameservers, and
kubelet then warns DNSConfigForming on every sync. DNS still resolves, so nothing else reports it.
`dhcp6-overrides` does not govern resolvers a router advertisement supplies; `ra-overrides` does.
"""

from _setup_render import rendered_component_text
from lib import yaml_fast
from lib.json_types import as_object

_TEMPLATE = "netplan-dns.yaml.j2"

# `ra-overrides` is the one an author is most likely to leave out.
_REQUIRED_OVERRIDES = ("dhcp4-overrides", "dhcp6-overrides", "ra-overrides")


def _links(text: str) -> dict[str, dict]:
    """Each link's settings in a rendered netplan file, or in its bare `ethernets` mapping."""
    doc: dict = as_object(yaml_fast.safe_load(text), "netplan file")
    return doc["network"]["ethernets"] if "network" in doc else doc


def overrides_missing_use_dns_false(text: str) -> list[str]:
    """Override keys that some link lacks, or holds without `use-dns: false`."""
    links = _links(text).values()
    return [
        key
        for key in _REQUIRED_OVERRIDES
        if not links
        or any((link.get(key) or {}).get("use-dns") is not False for link in links)
    ]


def test_the_live_template_suppresses_all_three_resolver_sources() -> None:
    text = rendered_component_text("k3s-host-dns", _TEMPLATE)
    assert "eno1" in _links(text)
    assert overrides_missing_use_dns_false(text) == []


def test_a_missing_ra_override_is_flagged() -> None:
    """The exact regression: the two DHCP overrides look complete and leave RA untouched."""
    doc = """
        eth0:
          dhcp4-overrides:
            use-dns: false
          dhcp6-overrides:
            use-dns: false
    """
    assert overrides_missing_use_dns_false(doc) == ["ra-overrides"]
