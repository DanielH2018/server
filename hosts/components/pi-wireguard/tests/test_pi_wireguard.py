"""The Pi's VPN check and its device command, run against stub `wg`, `ip` and `qrencode`.

Run: uv run pytest hosts/components/pi-wireguard/tests/test_pi_wireguard.py
"""

from pathlib import Path

import _host_packages
import pytest
from _host_packages import installed_check_list
from _shell_render import rendered_shell_text
from lib.proc_testing import fake_bin, run
from lib.repo_paths import REPO

CHECK = rendered_shell_text("components", "pi-wireguard", "pi-wireguard-check.sh.j2")
CHECK_LIB = REPO / "hosts/components/check-lib/files/homelab-check-lib.sh"
CONF = """\
[Interface]
PrivateKey = server-private
Address = 10.8.0.1/24
ListenPort = 51822
MTU = 1420
PostUp = iptables -I FORWARD -i %i -j ACCEPT

# Client: one (1)
[Peer]
PublicKey = zz-one=
PresharedKey = psk-one=
AllowedIPs = 10.8.0.2/32

# Client: two (2)
[Peer]
PublicKey = aa-two=
PresharedKey = psk-two=
AllowedIPs = 10.8.0.3/32, 192.0.2.0/24
"""
RUNNING = {
    "public-key": "public-of-server-private",
    "listen-port": "51822",
    "preshared-keys": "zz-one=\tpsk-one=\naa-two=\tpsk-two=",
    "allowed-ips": "zz-one=\t10.8.0.2/32\naa-two=\t10.8.0.3/32 192.0.2.0/24",
    "address": "3: wg0    inet 10.8.0.1/24 scope global wg0",
    "link": "3: wg0: <POINTOPOINT,NOARP,UP> mtu 1420 qdisc noqueue state UNKNOWN",
}
FIELDS = ("public key", "port", "address", "MTU", "devices")
STUBS = {
    "wg": """\
case "$1" in
  genkey) echo new-private ;;
  genpsk) echo new-psk ;;
  pubkey) echo "public-of-$(cat)" ;;
  show) cat "$PI/$3" ;;
  set)
    [ ! -e "$PI/refuse" ] || { echo "Unable to modify interface" >&2; exit 1; }
    echo "$*" >>"$PI/sets"
    ;;
esac
""",
    "ip": 'case "$*" in *address*) cat "$PI/address" ;; *) cat "$PI/link" ;; esac\n',
    "qrencode": 'cat >"$PI/qr"\n',
}


class Pi:
    """The board: one file under `root` for each value the running VPN reports."""

    def __init__(self, tmp_path: Path) -> None:
        self.root = tmp_path / "pi"
        self.root.mkdir()
        for name, text in RUNNING.items():
            (self.root / name).write_text(text + "\n")
        self.conf = tmp_path / "wg0.conf"
        self.conf.write_text(CONF)
        self.bin = fake_bin(
            tmp_path / "bin",
            **{k: f"#!/usr/bin/env bash\n{v}" for k, v in STUBS.items()},
        )

    def command(self, *argv: str):
        env = {
            "PATH": "/usr/bin:/bin",
            "PI": str(self.root),
            "WG_CONF": str(self.conf),
            "CHECK_LIB": str(CHECK_LIB),
            "TEXTFILE_DIR": str(self.root),
            "CHECK_LIST": installed_check_list(self.root),
        }
        return run(list(argv), stub_bin=self.bin, env=env)

    def check(self) -> tuple[list[str], str]:
        """The lines the check prints, and the success value it publishes."""
        printed = self.command("bash", "-c", CHECK).stdout.splitlines()
        textfile = (self.root / "pi-wireguard.prom").read_text()
        [verdict] = [
            line.split()[-1]
            for line in textfile.splitlines()
            if line.startswith("homelab_check_success{")
        ]
        return printed, verdict


@pytest.fixture
def pi(tmp_path) -> Pi:
    return Pi(tmp_path)


@pytest.fixture(scope="module")
def device_script(tmp_path_factory) -> Path:
    package = _host_packages.package("daniel-pi0")
    path = tmp_path_factory.mktemp("device") / "pi-wireguard-device"
    path.write_bytes(package.files["/usr/lib/homelab/pi-wireguard-device"][0])
    return path


def test_a_config_equal_to_the_running_vpn_passes_and_prints_nothing(pi):
    assert pi.check() == ([], "1")


@pytest.mark.parametrize(
    ("reported", "value", "field"),
    [
        ("public-key", "other", "public key"),
        ("listen-port", "51820", "port"),
        ("address", "3: wg0    inet 10.9.0.1/24 scope global wg0", "address"),
        ("link", "3: wg0: <UP> mtu 1380 qdisc noqueue", "MTU"),
        ("preshared-keys", "zz-one=\tother\naa-two=\tpsk-two=", "devices"),
        ("allowed-ips", "zz-one=\t10.8.0.2/32", "devices"),
    ],
)
def test_each_field_that_differs_fails_the_check_and_is_named_alone(
    pi, reported, value, field
):
    (pi.root / reported).write_text(value + "\n")
    printed, verdict = pi.check()
    assert printed == [f"{field}: differ"]
    assert verdict == "0"


def test_a_vpn_that_is_not_running_fails_the_check(pi):
    for name in RUNNING:
        (pi.root / name).unlink()
    assert pi.check() == ([f"{f}: differ" for f in FIELDS], "0")
    # With no config either, both sides of each field are empty.
    pi.conf.unlink()
    assert pi.check() == ([f"{f}: differ" for f in FIELDS], "0")


def test_a_new_device_gets_the_next_address_and_a_config_that_reaches_the_server(
    pi, device_script
):
    before = CONF.partition("\n\n")[2].strip()
    done = pi.command("python3", str(device_script), "add", "tablet")
    assert done.returncode == 0, done.stderr
    assert done.stdout == (
        f"{before}\n\n# Client: tablet\n[Peer]\nPublicKey = public-of-new-private\n"
        "PresharedKey = new-psk\nAllowedIPs = 10.8.0.4/32\n"
    )
    config = (pi.root / "qr").read_text().splitlines()
    assert {
        "PrivateKey = new-private",
        "Address = 10.8.0.4/24",
        "DNS = 1.1.1.1",
        "PublicKey = public-of-server-private",
        "PresharedKey = new-psk",
    } <= set(config)
    [endpoint] = [x for x in config if x.startswith("Endpoint = wireguard.")]
    assert endpoint.endswith(":51822")


def test_removing_a_device_leaves_every_other_one_as_it_was(pi, device_script):
    server, _, devices = CONF.partition("\n\n")
    added = pi.command("python3", str(device_script), "add", "tablet").stdout
    pi.conf.write_text(f"{server}\n\n{added}")
    listed = pi.command("python3", str(device_script), "list").stdout
    assert "tablet  10.8.0.4/32" in listed.splitlines()
    done = pi.command("python3", str(device_script), "remove", "tablet")
    assert done.stdout.strip() == devices.strip()


@pytest.mark.parametrize("refused", [False, True], ids=["cut off", "wg refuses"])
def test_removing_a_device_cuts_it_off_the_running_interface_or_says_it_did_not(
    pi, device_script, refused
):
    if refused:
        (pi.root / "refuse").touch()
    done = pi.command("python3", str(device_script), "remove", "one")
    assert done.stdout.startswith("# Client: two")
    sets = pi.root / "sets"
    if refused:
        assert done.returncode != 0
        assert "one: still connected" in done.stderr
    else:
        assert done.returncode == 0, done.stderr
        assert sets.read_text() == "set wg0 peer zz-one= remove\n"


def test_the_last_device_is_cut_off_although_it_stays_in_the_list(pi, device_script):
    server, _, _ = CONF.partition("\n\n")
    only = pi.command("python3", str(device_script), "remove", "two").stdout
    pi.conf.write_text(f"{server}\n\n{only}")
    done = pi.command("python3", str(device_script), "remove", "one")
    assert (done.returncode, done.stdout) == (1, "")
    assert "cut off" in done.stderr
    assert (pi.root / "sets").read_text().endswith("set wg0 peer zz-one= remove\n")


@pytest.mark.parametrize("argv", [("add", "one"), ("remove", "three"), ("add", "a\nb")])
def test_a_device_that_cannot_be_changed_prints_no_list(pi, device_script, argv):
    done = pi.command("python3", str(device_script), *argv)
    assert done.returncode != 0
    assert done.stdout == ""
