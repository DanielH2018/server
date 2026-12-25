"""The Pi's power waker, run tick by tick against a fake clock, fake pings and a captured packet.

`Lan` runs the real script once per simulated minute under a scratch root. Its `up` set names the
addresses that answer, and its stub sender records each wake instead of sending one. No test here
reaches the LAN: the packet test sends to the loopback broadcast address.

Run: uv run pytest hosts/components/pi-power-wake/tests/test_pi_power_wake.py
"""

import re
import shutil
import socket
from pathlib import Path

import pi_wake_packet
import pytest
from _shell_render import rendered_shell_text
from lib.proc_testing import fake_bin, run, write_exec
from lib.repo_paths import REPO

SCRIPT = rendered_shell_text("components", "pi-power-wake", "pi-power-wake.sh.j2")
CHECK_LIB = REPO / "hosts/components/check-lib/files/homelab-check-lib.sh"
SIGNAL, BOX, SERVER = "192.0.2.137", "192.0.2.215", "192.0.2.161"
ALL = frozenset({SIGNAL, BOX, SERVER})
HOSTS = frozenset({BOX, SERVER})
SUBNET = "192.0.2.0/24"
BOX_MAC, SERVER_MAC = "02:00:00:00:00:15", "02:00:00:00:00:61"
BOX_WIFI_MAC = "02:00:00:00:01:15"
EPOCH = 1_800_000_000

# An address in `flaky` loses the first ping of a tick and answers the retry.
PING = """\
target="${@: -1}"
[[ "$*" == *"-c 1 "* ]] && grep -qxF "$target" "$LAN/flaky" && exit 1
grep -qxF "$target" "$LAN/up"
"""
DATE = """\
if [[ "$*" == "+%s" ]]; then cat "$LAN/epoch"; else exec /usr/bin/date "$@"; fi
"""


class Lan:
    """The Pi's view of the LAN, one minute per `tick`."""

    def __init__(self, tmp_path: Path) -> None:
        self.root = tmp_path / "root"
        self.minute = 60
        self.tick_s = 60
        self.state = self.root / "var/lib/pi-power-wake"
        self.synchronized = self.root / "run/systemd/timesync/synchronized"
        self.textfiles = tmp_path / "textfile"
        for directory in (
            self.state,
            self.root / "run/pi-power-wake",
            self.synchronized.parent,
            self.root / "proc/net",
            self.root / "usr/lib/homelab",
            self.textfiles,
        ):
            directory.mkdir(parents=True)
        self.synchronized.touch()
        self.script = write_exec(tmp_path / "pi-power-wake", SCRIPT)
        shutil.copy(CHECK_LIB, self.root / "usr/lib/homelab/homelab-check-lib.sh")
        write_exec(
            self.root / "usr/lib/homelab/pi-wake-packet",
            "#!/usr/bin/env bash\n"
            '[[ ! -e "$LAN/sender-broken" ]] || exit 1\n'
            'echo "$(cat "$LAN/epoch") $*" >>"$LAN/sent"\n',
        )
        self.bin = fake_bin(
            tmp_path / "bin",
            ping=f"#!/usr/bin/env bash\n{PING}",
            date=f"#!/usr/bin/env bash\n{DATE}",
        )
        (self.root / "flaky").touch()
        self.uptime = 3600
        self.neighbours({BOX: BOX_MAC, SERVER: SERVER_MAC})

    def neighbours(self, macs: dict[str, str]) -> None:
        rows = [f"{ip} 0x1 0x2 {mac} * eth0\n" for ip, mac in macs.items()]
        (self.root / "proc/net/arp").write_text(
            "IP address HW type Flags HW address Mask Device\n" + "".join(rows)
        )

    def command(self, *argv: str):
        return run(
            ["bash", str(self.script), *argv],
            stub_bin=self.bin,
            env={
                "PATH": "/usr/bin:/bin",
                "LAN": str(self.root),
                "PI_POWER_WAKE_ROOT": str(self.root),
                "TEXTFILE_DIR": str(self.textfiles),
            },
        )

    def tick(self, up: frozenset[str]):
        """Advance the clock a minute and run one tick with `up` answering.

        `tick_s` is the seconds the uptime clock moves, which the timer's accuracy varies.
        """
        self.minute += 1
        self.uptime += self.tick_s
        (self.root / "up").write_text("".join(f"{ip}\n" for ip in up))
        (self.root / "epoch").write_text(f"{EPOCH + self.minute * 60}\n")
        (self.root / "proc/uptime").write_text(f"{self.uptime}.37 1.00\n")
        return self.command(
            "watch",
            SIGNAL,
            SUBNET,
            f"daniel-box={BOX}",
            f"daniel-server={SERVER}",
        )

    def run(self, minutes: int, up: frozenset[str]) -> None:
        for _ in range(minutes):
            result = self.tick(up)
            assert result.returncode == 0, result.stderr

    def outage(self) -> None:
        """Mains fails, and the UPS chain takes both hosts down 6 minutes later."""
        self.run(2, ALL)
        self.run(6, HOSTS)
        self.run(3, frozenset())

    def reboot(self) -> None:
        shutil.rmtree(self.root / "run/pi-power-wake")
        (self.root / "run/pi-power-wake").mkdir()
        self.uptime = 0

    @property
    def sent(self) -> list[tuple[int, str]]:
        """Each wake as (minute, addresses)."""
        path = self.root / "sent"
        if not path.exists():
            return []
        lines = [line.split(" ", 2) for line in path.read_text().splitlines()]
        assert all(subnet == SUBNET for _, subnet, _ in lines)
        return [((int(epoch) - EPOCH) // 60, macs) for epoch, _, macs in lines]

    @property
    def woken(self) -> list[str]:
        return [macs for _, macs in self.sent]

    def metric(self, name: str) -> float:
        text = (self.textfiles / "pi-power-wake.prom").read_text()
        [value] = re.findall(rf"^{re.escape(name)} (\S+)$", text, re.M)
        return float(value)

    @property
    def healthy(self) -> bool:
        return self.metric('homelab_check_success{check="pi-power-wake"}') == 1


@pytest.fixture
def lan(tmp_path) -> Lan:
    return Lan(tmp_path)


def test_an_outage_wakes_both_hosts_once_mains_has_held_for_five_minutes(lan):
    lan.outage()
    returned = lan.minute + 1
    lan.run(5, frozenset({SIGNAL}))
    assert lan.sent == []

    lan.run(1, frozenset({SIGNAL}))

    assert lan.sent == [(returned + 5, BOX_MAC), (returned + 5, SERVER_MAC)]


def test_ticks_that_fire_early_still_see_the_host_up_at_four_minutes(lan):
    lan.run(2, ALL)
    lan.tick_s = 59
    lan.run(5, HOSTS)
    lan.run(3, frozenset())
    lan.tick_s = 60
    lan.run(6, frozenset({SIGNAL}))
    assert lan.woken == [BOX_MAC, SERVER_MAC]


def test_a_host_that_finishes_its_shutdown_after_mains_returns_is_woken(lan):
    lan.run(2, ALL)
    lan.run(6, HOSTS)
    lan.run(3, ALL)
    lan.run(10, frozenset({SIGNAL, SERVER}))
    assert lan.woken == [BOX_MAC]


@pytest.mark.parametrize(
    "before_mains_returns",
    [
        pytest.param([(3, HOSTS), (5, frozenset())], id="down-3-minutes-after-mains"),
        pytest.param([(3, frozenset({SIGNAL})), (9, frozenset())], id="down-before"),
        pytest.param([(9, frozenset({SIGNAL}))], id="no-outage"),
        pytest.param([(40, HOSTS), (5, frozenset())], id="signal-silent-for-40-min"),
    ],
)
def test_a_planned_power_off_is_never_woken(lan, before_mains_returns):
    lan.run(2, ALL)
    for minutes, up in before_mains_returns:
        lan.run(minutes, up)
    lan.run(10, frozenset({SIGNAL}))
    assert lan.sent == []


def test_a_host_that_rode_out_a_short_outage_can_be_powered_off_by_hand(lan):
    lan.run(2, ALL)
    lan.run(5, HOSTS)
    lan.run(7, ALL)
    lan.run(10, frozenset({SIGNAL, SERVER}))
    assert lan.sent == []


def test_a_signal_already_silent_on_the_first_tick_starts_no_outage(lan):
    lan.run(8, HOSTS)
    lan.run(3, frozenset())
    lan.run(10, frozenset({SIGNAL}))
    assert lan.sent == []


def test_a_host_that_went_down_while_no_tick_ran_is_not_woken(lan):
    lan.run(2, ALL)
    lan.run(6, HOSTS)
    lan.minute += 10
    lan.uptime += 600
    lan.run(3, frozenset())
    lan.run(10, frozenset({SIGNAL}))
    assert lan.sent == []


def test_a_lost_ping_is_not_a_silent_signal(lan):
    lan.run(2, ALL)
    (lan.root / "flaky").write_text(f"{SIGNAL}\n")
    lan.run(6, ALL)
    (lan.root / "flaky").write_text("")
    lan.run(12, frozenset({SIGNAL}))
    assert lan.sent == []


def test_a_gap_in_the_returned_signal_restarts_its_five_minutes(lan):
    lan.outage()
    lan.run(4, frozenset({SIGNAL}))
    lan.run(1, frozenset())
    returned = lan.minute + 1
    lan.run(7, frozenset({SIGNAL}))
    assert [minute for minute, _ in lan.sent] == [returned + 5] * 2


def test_an_outage_gets_two_wakes_ten_minutes_apart(lan):
    lan.outage()
    lan.run(40, frozenset({SIGNAL, SERVER}))
    first, second = [minute for minute, macs in lan.sent if macs == BOX_MAC]
    assert second - first == 10


def test_a_host_powered_off_again_on_battery_gets_no_third_wake(lan):
    lan.outage()
    for _ in range(4):
        lan.run(12, frozenset({SIGNAL, SERVER}))
        lan.run(9, ALL)
    assert lan.woken.count(BOX_MAC) == 2


def test_a_recovered_host_powered_off_later_is_not_woken(lan):
    lan.outage()
    lan.run(6, frozenset({SIGNAL}))
    lan.run(16, ALL)
    lan.run(15, frozenset({SIGNAL}))
    assert len(lan.sent) == 2


def test_a_second_outage_gets_its_own_two_wakes(lan):
    for _ in range(2):
        lan.outage()
        lan.run(17, frozenset({SIGNAL}))
        lan.run(16, ALL)
    assert lan.woken.count(BOX_MAC) == 4


def test_the_hold_stops_waking_until_it_is_released(lan):
    held = lan.command("hold")
    assert held.returncode == 0 and "held since" in held.stdout
    lan.outage()
    lan.run(10, frozenset({SIGNAL}))
    assert lan.sent == []
    assert lan.metric("homelab_power_wake_held_since_timestamp_seconds") > 0
    assert "held since" in lan.command("status").stdout

    assert "not held" in lan.command("release").stdout
    lan.run(1, frozenset({SIGNAL}))

    assert lan.woken == [BOX_MAC, SERVER_MAC]
    assert lan.metric("homelab_power_wake_held_since_timestamp_seconds") == 0


@pytest.mark.parametrize(
    "record",
    [
        pytest.param(None, id="missing"),
        pytest.param("", id="empty"),
        pytest.param(f"macs={BOX_MAC} outage=1800003600 wakes=0", id="cut-short"),
        pytest.param(
            f"macs={BOX_MAC} outage=a[$(touch x)] wakes=0 tried=0 woken=0",
            id="not-a-number",
        ),
        pytest.param(
            f"macs={BOX_MAC} outage={EPOCH - 2 * 86400} wakes=0 tried=0 woken=0",
            id="stale",
        ),
        pytest.param(
            f"macs={BOX_MAC} outage={EPOCH + 9 * 86400} wakes=0 tried=0 woken=0",
            id="future",
        ),
    ],
)
def test_an_unusable_record_wakes_nothing(lan, record):
    if record is not None:
        (lan.state / "daniel-box.state").write_text(record + "\n")
    lan.run(10, frozenset({SIGNAL, SERVER}))
    assert lan.sent == []


def test_an_outage_survives_a_reboot_of_the_pi(lan):
    lan.outage()
    lan.reboot()
    lan.synchronized.unlink()
    lan.run(8, frozenset({SIGNAL}))
    assert lan.sent == [], "the record's age is unknown until the clock is set"

    lan.synchronized.touch()
    lan.run(1, frozenset({SIGNAL}))

    assert lan.woken == [BOX_MAC, SERVER_MAC]


def test_a_host_with_no_known_address_is_reported_and_sent_nothing(lan):
    lan.neighbours({SERVER: SERVER_MAC})
    lan.outage()
    lan.run(5, frozenset({SIGNAL}))
    result = lan.tick(frozenset({SIGNAL}))

    assert lan.woken == [SERVER_MAC]
    assert "daniel-box: mains is back, not woken: no address is known" in result.stderr
    assert lan.metric('homelab_power_wake_address_known{host="daniel-box"}') == 0
    assert lan.metric('homelab_power_wake_address_known{host="daniel-server"}') == 1
    assert not lan.healthy


def test_status_names_a_host_whose_address_was_never_learned(lan):
    lan.neighbours({SERVER: SERVER_MAC})
    lan.run(1, ALL)
    status = lan.command("status").stdout
    assert "daniel-box: address unknown" in status
    assert "daniel-server: address known" in status


def test_a_wake_that_cannot_be_sent_fails_the_check_and_is_not_the_last_wake(lan):
    lan.outage()
    (lan.root / "sender-broken").touch()
    lan.run(5, frozenset({SIGNAL}))
    result = lan.tick(frozenset({SIGNAL}))
    assert result.returncode == 1 and "could not be sent" in result.stderr
    lan.run(5, frozenset({SIGNAL}))

    assert not lan.healthy
    last = 'homelab_power_wake_last_timestamp_seconds{host="daniel-box"}'
    assert lan.metric(last) == 0


def test_a_host_still_down_after_two_wakes_fails_the_check_until_it_is_up(lan):
    lan.outage()
    lan.run(16, frozenset({SIGNAL, SERVER}))
    assert len(lan.sent) == 2 and lan.healthy

    lan.run(10, frozenset({SIGNAL, SERVER}))
    assert not lan.healthy

    lan.run(1, ALL)
    assert lan.healthy


def test_a_host_whose_wifi_card_answered_is_woken_at_both_addresses(lan):
    lan.run(1, ALL)
    lan.neighbours({BOX: BOX_WIFI_MAC, SERVER: SERVER_MAC})
    lan.run(5, ALL)
    lan.outage()
    lan.run(6, frozenset({SIGNAL}))
    assert lan.woken == [f"{BOX_WIFI_MAC} {BOX_MAC}", SERVER_MAC]


def test_a_record_is_written_only_when_it_changes(lan):
    lan.run(1, ALL)
    record = lan.state / "daniel-box.state"
    written = record.stat().st_ino, record.stat().st_mtime_ns
    lan.run(12, ALL)
    assert (record.stat().st_ino, record.stat().st_mtime_ns) == written


def test_a_wake_that_cannot_be_counted_is_not_sent(lan):
    lan.outage()
    lan.run(5, frozenset({SIGNAL}))
    lan.state.chmod(0o500)
    result = lan.tick(frozenset({SIGNAL}))
    lan.state.chmod(0o700)
    assert not lan.healthy
    assert result.returncode == 1 and "cannot write" in result.stderr
    assert lan.sent == []


def test_the_metrics_show_the_last_wake_and_a_healthy_check(lan):
    lan.outage()
    lan.run(6, frozenset({SIGNAL}))
    minute, _ = lan.sent[0]
    last = lan.metric('homelab_power_wake_last_timestamp_seconds{host="daniel-box"}')
    assert last == EPOCH + minute * 60
    assert lan.metric("homelab_power_wake_signal_up") == 1
    assert lan.healthy


def test_a_signal_silent_for_a_day_fails_the_check(lan):
    lan.run(1, ALL)
    lan.minute += 1440
    lan.uptime += 86400
    result = lan.tick(HOSTS)
    assert "has not answered for a day" in result.stderr
    assert not lan.healthy


def test_the_broadcast_datagram_is_the_wake_payload():
    mac = "02:0a:0b:0c:0d:0e"
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as receiver:
        receiver.settimeout(5)
        receiver.bind(("127.255.255.255", 0))
        pi_wake_packet.send("127.0.0.0/8", [mac], port=receiver.getsockname()[1])
        payload = receiver.recv(2048)
    assert payload == b"\xff" * 6 + bytes([0x02, 0x0A, 0x0B, 0x0C, 0x0D, 0x0E]) * 16
