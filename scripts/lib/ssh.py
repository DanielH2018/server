"""The one way a script builds an `ssh` command line.

`ssh_argv` owns the options every call carries, the hop to daniel-pi0 through daniel-box, and the
options that share one connection per host. It returns an argv and runs nothing, so each caller
keeps its own timeout and error handling. `ssh_command` is the part before the host, for a program
such as rsync that takes the ssh command as an option.

The module imports nothing outside the standard library and `lib`, because `cc-wait landing-clear`
reaches it outside the project venv.
"""

import os
import shlex
import socket

from lib.inventory_lists import LANDING_HOST, PI_HOST

CONNECT_TIMEOUT_S = 10
# The master must outlive the longest cc-wait poll, or every poll opens a new sshd login.
MUX_PERSIST_S = 180
CONTROL_DIR_NAME = "fanout-ssh"
# Ends a session about 30 seconds after its network goes away, for one that outlives a command.
KEEPALIVE = ("-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=3")


def ssh_command(connect_timeout_s: int = CONNECT_TIMEOUT_S) -> list[str]:
    """`ssh` and the options every call carries: never prompt, and give up on a silent host."""
    return ["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={connect_timeout_s}"]


def ssh_argv(
    host: str,
    command: str,
    *,
    here: str | None = None,
    connect_timeout_s: int = CONNECT_TIMEOUT_S,
    control: str | None = None,
) -> list[str]:
    """The argv that runs the shell command `command` on `host`.

    Only `LANDING_HOST` holds a key daniel-pi0 accepts, so from any other host a command for the
    Pi runs through an ssh session on `LANDING_HOST`. The shell on `host` parses `command`
    either way.

    Args:
        host: The host to run on. Never this host: a local command needs no ssh.
        command: The command line the shell on `host` runs.
        here: This host's name, qualified or not. None reads it from the system.
        connect_timeout_s: Seconds each connection may take to open.
        control: The directory `control_dir` returned, to share one connection per host, or
            None for a connection per call.
    """
    ssh = ssh_command(connect_timeout_s)
    if host == PI_HOST:
        if (here or socket.gethostname()).split(".")[0] != LANDING_HOST:
            command = shlex.join([*ssh, host, command])
            host = LANDING_HOST
    return [*ssh, *(_mux_opts(control) if control else []), host, command]


def _mux_opts(control: str) -> list[str]:
    """The options that share one connection per host through sockets in `control`.

    `ufw limit ssh` rejects a sixth NEW connection in 30s and counts none that reuse one.
    `KEEPALIVE` bounds a master whose network went away.
    """
    return [
        "-o", "ControlMaster=auto", "-o", f"ControlPath={control}/%C",
        "-o", f"ControlPersist={MUX_PERSIST_S}",
        *KEEPALIVE,
    ]  # fmt: skip


def control_dir(environ: dict[str, str], uid: int) -> str | None:
    """The private directory for this user's ssh control sockets, creating it, or None.

    It sits in the user's runtime directory, which systemd keeps mode 0700 and empties at
    logout. A socket there is a live shell on the remote host, so a directory this user does
    not own, or one other users can enter, is refused rather than used. None, for a refused
    or missing directory, means ssh opens a connection per call.
    """
    runtime = environ.get("XDG_RUNTIME_DIR") or f"/run/user/{uid}"
    if not os.path.isdir(runtime):
        return None
    path = os.path.join(runtime, CONTROL_DIR_NAME)
    try:
        os.makedirs(path, mode=0o700, exist_ok=True)
        info = os.lstat(path)
    except OSError:
        return None
    if info.st_uid != uid or info.st_mode & 0o077 or not os.path.isdir(path):
        return None
    return path
