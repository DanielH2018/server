"""The ssh command line: its options, the hop to daniel-pi0, and the shared connection.

Every test asserts on the argv: leakguard fails a test that runs `ssh`, stubbed or not.
"""

import os
import shlex

from lib.ssh import control_dir, ssh_argv, ssh_command

INSPECT = "docker inspect $(docker ps -aq)"


def test_a_call_never_prompts_and_bounds_its_connect():
    assert ssh_argv("daniel-server", "echo hi", connect_timeout_s=8) == [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=8",
        "daniel-server",
        "echo hi",
    ]


def test_the_landing_host_reaches_the_pi_directly():
    argv = ssh_argv("daniel-pi0", INSPECT, here="daniel-box.lan")
    assert argv == [*ssh_command(), "daniel-pi0", INSPECT]


def test_another_host_reaches_the_pi_through_the_landing_host():
    *outer, inner = ssh_argv(
        "daniel-pi0", INSPECT, here="daniel-server", connect_timeout_s=25
    )
    assert outer == [*ssh_command(25), "daniel-box"]
    # Quoted for daniel-box's shell, so the Pi's own shell expands the substitution.
    assert f"'{INSPECT}'" in inner
    assert shlex.split(inner) == [*ssh_command(25), "daniel-pi0", INSPECT]


def test_a_control_directory_shares_the_connection_from_this_host_only():
    control = "/run/user/1000/fanout-ssh"
    *outer, inner = ssh_argv(
        "daniel-pi0", "true", here="daniel-server", control=control
    )
    assert "ControlMaster=auto" in outer
    assert f"ControlPath={control}/%C" in outer
    assert "Control" not in inner


def test_the_socket_directory_is_created_private(tmp_path):
    path = control_dir({"XDG_RUNTIME_DIR": str(tmp_path)}, os.getuid())
    assert path is not None
    assert path == str(tmp_path / "fanout-ssh")
    assert os.stat(path).st_mode & 0o777 == 0o700


def test_a_socket_directory_others_can_enter_is_refused(tmp_path):
    """The red half: a socket there is a shell on the remote host, so a shared one is unsafe."""
    shared = tmp_path / "fanout-ssh"
    shared.mkdir()
    shared.chmod(0o755)
    assert control_dir({"XDG_RUNTIME_DIR": str(tmp_path)}, os.getuid()) is None
    assert control_dir({"XDG_RUNTIME_DIR": str(tmp_path / "gone")}, os.getuid()) is None
