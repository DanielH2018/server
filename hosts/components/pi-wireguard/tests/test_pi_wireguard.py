"""The Pi's VPN check and its timed switch, run against stub `wg`, `ip`, `docker` and `systemctl`.

`Pi` holds one fake board: whether the container and the host's unit run, and what the running
VPN reports. The stub `systemd-run` records the command it was given, and a test fires the timer
by running that command.

Run: uv run pytest hosts/components/pi-wireguard/tests/test_pi_wireguard.py
"""

from pathlib import Path

import pytest
from lib.proc_testing import fake_bin, run
from lib.repo_paths import REPO

COMPONENT = REPO / "hosts/components/pi-wireguard"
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
    "public-key": "server-public",
    "listen-port": "51822",
    "preshared-keys": "zz-one=\tpsk-one=\naa-two=\tpsk-two=",
    "allowed-ips": "zz-one=\t10.8.0.2/32\naa-two=\t10.8.0.3/32 192.0.2.0/24",
    "address": "3: wg0    inet 10.8.0.1/24 scope global wg0",
    "link": "3: wg0: <POINTOPOINT,NOARP,UP> mtu 1420 qdisc noqueue state UNKNOWN",
}
STUBS = {
    "wg": """\
if [ "$1" = pubkey ]; then
  [ "$(cat)" = server-private ] && echo server-public
  exit
fi
[ -e "$PI/container" ] || [ -e "$PI/unit" ] || exit 1
cat "$PI/$3"
""",
    "ip": 'case "$*" in *address*) cat "$PI/address" ;; *) cat "$PI/link" ;; esac\n',
    "docker": """\
case "$1" in
  exec) [ -e "$PI/container" ] || exit 1; shift 2; exec "$@" ;;
  start) [ ! -e "$PI/unit" ] || exit 1; touch "$PI/container" ;;
  stop) rm "$PI/container" ;;
esac
""",
    "systemctl": """\
echo "$*" >>"$PI/systemctl"
case "$*" in
  "start homelab-wireguard.service")
    [ ! -e "$PI/container" ] && [ ! -e "$PI/unit-broken" ] || exit 1
    touch "$PI/unit" ;;
  "stop homelab-wireguard.service") rm -f "$PI/unit" ;;
  "stop homelab-wireguard-rollback.timer") rm "$PI/timer" ;;
esac
""",
    "systemd-run": """\
[ ! -e "$PI/timer" ] && [ ! -e "$PI/timer-broken" ] || exit 1
[ -e "$PI/container" ] || exit 1
printf '%s\\n' "$@" >"$PI/timer"
""",
}


class Pi:
    """The board: a file under `root` for each thing that runs, and one per reported value."""

    def __init__(self, tmp_path: Path) -> None:
        self.root = tmp_path / "pi"
        self.root.mkdir()
        for name, text in RUNNING.items():
            (self.root / name).write_text(text + "\n")
        (self.root / "container").touch()
        self.conf = tmp_path / "wg0.conf"
        self.conf.write_text(CONF)
        self.bin = fake_bin(
            tmp_path / "bin",
            **{k: f"#!/usr/bin/env bash\n{v}" for k, v in STUBS.items()},
        )

    def command(self, *argv: str):
        env = {"PATH": "/usr/bin:/bin", "PI": str(self.root), "WG_CONF": str(self.conf)}
        return run(["bash", *argv], stub_bin=self.bin, env=env)

    def check(self, *prefix: str):
        return self.command(str(COMPONENT / "pi-wireguard-check"), *prefix)

    def cutover(self, *argv: str):
        return self.command(str(COMPONENT / "pi-wireguard-cutover"), *argv)

    def fire_timer(self):
        """Run the command `systemd-run` was given, as the timer does."""
        argv = (self.root / "timer").read_text().split("\n")[:-1]
        return self.command(*[a for a in argv if not a.startswith("--")])

    def runs(self) -> set[str]:
        return {n for n in ("container", "unit", "timer") if (self.root / n).exists()}


@pytest.fixture
def pi(tmp_path) -> Pi:
    return Pi(tmp_path)


@pytest.mark.parametrize("prefix", [(), ("docker", "exec", "wg-easy")])
def test_a_config_equal_to_the_running_vpn_matches_and_prints_no_value(pi, prefix):
    done = pi.check(*prefix)
    assert done.returncode == 0, done.stdout + done.stderr
    fields = ("public key", "port", "address", "MTU", "devices")
    assert done.stdout == "".join(f"{f}: match\n" for f in fields)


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
def test_each_field_that_differs_is_named_alone(pi, reported, value, field):
    (pi.root / reported).write_text(value + "\n")
    done = pi.check()
    assert done.returncode == 1
    assert [x for x in done.stdout.splitlines() if "differ" in x] == [
        f"{field}: differ"
    ]


def test_a_vpn_that_is_not_running_differs_in_every_field_wg_reports(pi):
    (pi.root / "container").unlink()
    done = pi.check()
    assert done.returncode == 1
    assert {"public key: differ", "port: differ", "devices: differ"} <= set(
        done.stdout.splitlines()
    )


def test_the_timer_brings_the_container_back_and_a_second_run_changes_nothing(pi):
    done = pi.cutover("start", "3")
    assert done.returncode == 0, done.stdout + done.stderr
    assert pi.runs() == {"unit", "timer"}
    assert "--on-active=3min" in (pi.root / "timer").read_text()
    for _ in range(2):
        pi.fire_timer()
        assert "container" in pi.runs() and "unit" not in pi.runs()
    calls = (pi.root / "systemctl").read_text().splitlines()
    assert (
        calls.index("stop homelab-pi-recovery.timer homelab-pi-recovery.service") == 0
    )
    assert calls[-1] == "start homelab-pi-recovery.timer"


def test_a_new_vpn_that_does_not_start_is_switched_back_at_once(pi):
    (pi.root / "unit-broken").touch()
    done = pi.cutover("start")
    assert done.returncode == 1
    assert "SWITCHED BACK" in done.stderr
    assert pi.runs() == {"container"}


@pytest.mark.parametrize("fault", ["differs", "no-timer"])
def test_a_start_that_cannot_be_undone_or_proven_stops_nothing(pi, fault):
    if fault == "differs":
        (pi.root / "public-key").write_text("other\n")
    else:
        (pi.root / "timer-broken").touch()
    done = pi.cutover("start")
    assert done.returncode == 1
    assert "NOT SWITCHED" in done.stderr
    assert pi.runs() == {"container"}
    assert not (pi.root / "systemctl").exists()


def test_keep_cancels_the_timer_and_leaves_the_new_vpn_running(pi):
    pi.cutover("start")
    done = pi.cutover("keep")
    assert done.returncode == 0, done.stdout + done.stderr
    assert pi.runs() == {"unit"}


def test_keep_after_the_timer_fired_says_the_new_vpn_is_not_running(pi):
    pi.cutover("start")
    pi.fire_timer()
    (pi.root / "timer").unlink()
    done = pi.cutover("keep")
    assert done.returncode == 1
    assert "NOT KEPT" in done.stderr
