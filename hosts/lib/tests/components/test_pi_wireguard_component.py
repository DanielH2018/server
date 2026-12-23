"""The rendered `pi-wireguard` component: what daniel-pi's package installs for the backup VPN.

The two scripts run against a stub board in
`hosts/components/pi-wireguard/tests/test_pi_wireguard.py`.

Run: uv run pytest hosts/lib/tests/components/test_pi_wireguard_component.py
"""

import pytest

from renderer.renderer_lib import host as host_mode

CONF = "/etc/wireguard/wg0.conf"
OVERRIDE = "/etc/apparmor.d/local/wg-quick"


@pytest.fixture(scope="module")
def package() -> host_mode.Package:
    return host_mode.render_host("daniel-pi")


def test_wg_quicks_apparmor_profile_reads_the_file_the_config_link_resolves_to(package):
    """AppArmor judges the resolved path, so a moved output would stop wg-quick at its config."""
    assert package.files[OVERRIDE][0].decode() == f"file r {package.links[CONF]},\n"
    assert package.activations[OVERRIDE] == "reload:apparmor.service"


def test_the_vpn_ships_switched_off_while_the_container_serves_its_port(package):
    assert "homelab-wireguard.service" in package.units()
    assert "homelab-wireguard.service" not in package.enable_links()


def test_the_config_reads_both_secrets_and_undoes_every_rule_it_adds(package):
    template = f"/usr/lib/homelab/secret-templates{CONF}"
    lines = package.files[template][0].decode().splitlines()
    assert "PrivateKey = ${pi_wireguard_private_key}" in lines
    assert lines[-1] == "${pi_wireguard_peers}"
    ups = [x.removeprefix("PostUp = ") for x in lines if x.startswith("PostUp")]
    downs = [x.removeprefix("PostDown = ") for x in lines if x.startswith("PostDown")]
    assert ups
    assert downs == [u.replace(" -I ", " -D ").replace(" -A ", " -D ") for u in ups]
