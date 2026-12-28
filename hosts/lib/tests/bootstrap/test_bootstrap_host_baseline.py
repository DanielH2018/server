"""Step 4 of `hosts/bootstrap-host.sh` holds the host baseline no package can (H7.58).

The Pi's swap file comes before its first heavy apt. Every host gets the `ssh-users` group and the
sys user's membership before step 5 installs sshd's AllowGroups, and the networkd-dispatcher mask.

Run: uv run pytest hosts/lib/tests/bootstrap/test_bootstrap_host_baseline.py
"""

import pytest
from _bootstrap_host import AGENT_ENV, FakeHost, stocked_server


def test_the_pi_creates_its_swap_file_before_its_first_apt(tmp_path):
    host = FakeHost(tmp_path)
    host._stub(
        "dpkg-query",
        "case $3 in snapd) echo 'install ok installed' ;; *) exit 1 ;; esac",
    )
    host._stub("apt-get", f'echo "apt $*" >> {host.log}')

    result = host.run("daniel-pi0", "--until", "4")

    assert result.returncode == 0, result.stderr
    swap = host.root / "swapfile"
    commands = host.commands()
    purge = next(i for i, c in enumerate(commands) if c.startswith("apt purge"))
    assert commands.index(f"swapon {swap}") < purge
    assert f"fallocate -l 1G {swap}.tmp" in commands
    assert f"mkswap {swap}.tmp" in commands
    assert (host.root / "etc/fstab").read_text() == "/swapfile none swap sw 0 0\n"
    assert swap.stat().st_mode & 0o777 == 0o600


def test_a_pi_rerun_keeps_its_swap_file_and_fstab_line_and_formats_nothing(tmp_path):
    host = FakeHost(tmp_path)
    swap = host.root / "swapfile"
    (host.root / "etc").mkdir(parents=True, exist_ok=True)
    swap.write_text("live swap")
    (host.root / "etc/fstab").write_text("/swapfile none swap sw 0 0\n")
    host._stub(
        "swapon",
        f'if [ "$1" = --show=NAME ]; then echo {swap}; else echo "swapon $*" >> {host.log}; fi',
    )

    result = host.run("daniel-pi0", "--until", "4")

    assert result.returncode == 0, result.stderr
    assert swap.read_text() == "live swap"
    assert (host.root / "etc/fstab").read_text() == "/swapfile none swap sw 0 0\n"
    assert not [c for c in host.commands() if c.split()[0] in {"mkswap", "swapon"}]


@pytest.mark.parametrize("hostname", ["daniel-pi0", "daniel-server"])
def test_every_host_gets_ssh_users_and_the_networkd_dispatcher_mask_in_step_4(
    tmp_path, hostname
):
    host = (
        stocked_server(tmp_path) if hostname == "daniel-server" else FakeHost(tmp_path)
    )
    flags = ["--offline", str(host.kit)] if hostname == "daniel-server" else []

    result = host.run(hostname, "--until", "4", *flags, **AGENT_ENV)

    assert result.returncode == 0, result.stderr
    commands = host.commands()
    assert "groupadd ssh-users" in commands
    assert "usermod -aG ssh-users ubuntu" in commands
    assert "systemctl mask networkd-dispatcher.service" in commands


@pytest.mark.parametrize(
    ("hostname", "expected"),
    [
        ("daniel-box", ["apt-get purge -y --autoremove snapd"]),
        (
            "daniel-server",
            ["apt-get purge -y --autoremove snapd kdump-tools", "update-grub"],
        ),
    ],
)
def test_a_server_purges_its_unused_packages_and_then_rewrites_grub(
    tmp_path, hostname, expected
):
    host = FakeHost(tmp_path, hostname=hostname)
    host.stock_kit()
    host._stub(
        "dpkg-query",
        "case $3 in snapd|kdump-tools) echo 'install ok installed' ;; *) exit 1 ;; esac",
    )

    result = host.run(hostname, "--until", "4", "--offline", str(host.kit), **AGENT_ENV)

    assert result.returncode == 0, result.stderr
    writes = [
        c for c in host.commands() if c.startswith(("apt-get purge", "update-grub"))
    ]
    assert writes == expected
