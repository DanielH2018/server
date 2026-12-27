"""Which hostnames renderer/template_filters/entry_fields.py takes from the entries, and in what order."""

from renderer.template_filters.entry_fields import lan_hostnames


def test_lan_hostnames_takes_each_hostname_then_its_extras() -> None:
    entries = [
        {"name": "wg-easy", "port": 51821, "hostname": "wg"},
        {"name": "autoheal"},
        {"name": "obs", "hostname": "grafana", "extra_hostnames": ["prom"]},
        {"name": "dns", "extra_hostnames": ["dns-alias"]},
        {"name": "glances", "port": 61208, "hostname": "glances"},
    ]
    assert lan_hostnames(entries) == ["wg", "grafana", "prom", "dns-alias", "glances"]
