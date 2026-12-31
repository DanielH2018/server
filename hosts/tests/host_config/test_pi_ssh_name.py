"""The two servers name each Pi and pin its host key.

Run: uv run pytest hosts/tests/host_config/test_pi_ssh_name.py
"""

import re

import pytest
from _host_packages import package
from lib.estate import host_vars

PIS = ("daniel-pi0", "daniel-pi5")


@pytest.mark.parametrize("server", ["daniel-box", "daniel-server"])
def test_a_server_names_each_pi_and_pins_its_host_key(server) -> None:
    built = package(server)
    known = built.files["/etc/ssh/ssh_known_hosts"][0].decode().splitlines()
    names = {e["line"]: e["regexp"] for e in built.lines if e["path"] == "/etc/hosts"}
    for pi in PIS:
        ip, key = host_vars(pi)["server_ip"], host_vars(pi)["ssh_host_ed25519_key"]
        assert f"{pi},{ip} {key}" in known
        # The regexp takes the old line of this name over after an address change.
        assert re.search(names[f"{ip} {pi}"], f"192.0.2.1 {pi}")
