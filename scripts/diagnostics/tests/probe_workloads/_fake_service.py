"""Fake kubectl, sops, curl and ssh that together answer like one app in the cluster.

They are executables first on PATH, so a test patches no module. The fake curl connects only from
the node holding the pod, as the NetworkPolicy refuses a host process on the other node, and the
fake ssh runs its command as if on the named host. What reaches stdout therefore depends on the
probe routing the request correctly.
"""

import socket
import sys
from pathlib import Path

import pytest

from lib.proc_testing import fake_bin, path_with

HERE = socket.gethostname().split(".")[0]

KUBECTL = """
args = sys.argv[1:]
if "nodes" in args:
    print(json.dumps({"items": [{"metadata": {"name": "daniel-box"}}]}))
elif "endpointslices" in args and f"kubernetes.io/service-name={NAME}" in args:
    endpoint = {"nodeName": os.environ["POD_NODE"], "conditions": {"ready": True}}
    labels = {"kubernetes.io/service-name": NAME}
    print(json.dumps({"items": [{"metadata": {"labels": labels}, "endpoints": [endpoint]}]}))
elif "service" in args and NAME in args:
    print(IP, end="")
else:
    sys.exit("no such service")
"""

SOPS = """
if f'["{NAME}_api_key"]' not in sys.argv:
    sys.exit(f"fake sops holds only {NAME}_api_key")
print(KEY)
"""

CURL = """
url, config = sys.argv[-1], sys.stdin.read()
if os.environ.get("FAKE_RUNS_ON", HERE) != os.environ["POD_NODE"]:
    sys.exit("curl: (7) Failed to connect")
if PIN and ("--resolve" not in sys.argv or sys.argv[sys.argv.index("--resolve") + 1] != PIN):
    sys.exit("curl: (6) Could not resolve host")
max_time = int(sys.argv[sys.argv.index("--max-time") + 1])
path = url.removeprefix(PREFIX)
if path == SLOW_ROUTE and max_time < 120:
    sys.exit(f"curl: (28) Operation timed out after {max_time}001 milliseconds")
if AUTH not in config:
    print("<html>401 Unauthorized</html>")
elif not url.startswith(PREFIX) or path not in ROUTES:
    print("<html>404 Not Found</html>")
else:
    print(json.dumps(ROUTES[path]))
"""

SSH = """
args = sys.argv[1:]
while args[0] == "-o":
    args = args[2:]
host, remote = args
env = {**os.environ, "FAKE_RUNS_ON": host}
sys.exit(subprocess.run(shlex.split(remote), env=env).returncode)
"""


def install(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    name: str,
    ip: str,
    key: str,
    auth: str,
    prefix: str,
    routes: dict,
    pin: str = "",
    slow_route: str = "",
) -> None:
    """Put the four fakes for Service `name` first on PATH.

    The pod sits on this host (`HERE`) until a test sets `POD_NODE`.

    Args:
        tmp_path: Where the executables go.
        monkeypatch: Sets the environment the fakes read.
        name: The Service's name; its key is the SOPS entry `<name>_api_key`.
        ip: The Service's ClusterIP.
        key: The API key the fake sops returns.
        auth: The header text curl must read on stdin.
        prefix: The URL each path in `routes` follows.
        routes: The API's JSON answer for each path.
        pin: The `--resolve` value curl must carry, if the app needs one.
        slow_route: A path that times out under a `--max-time` below 120 seconds.
    """
    values = {
        "NAME": name,
        "IP": ip,
        "KEY": key,
        "AUTH": auth,
        "PREFIX": prefix,
        "ROUTES": routes,
        "PIN": pin,
        "SLOW_ROUTE": slow_route,
        "HERE": HERE,
    }
    prelude = (
        f"#!{sys.executable}\nimport json, os, shlex, subprocess, sys\n"
        + "".join(f"{variable} = {value!r}\n" for variable, value in values.items())
    )
    scripts = {"kubectl": KUBECTL, "sops": SOPS, "curl": CURL, "ssh": SSH}
    bin_dir = fake_bin(
        tmp_path / "bin", **{tool: prelude + body for tool, body in scripts.items()}
    )
    kubeconfig = tmp_path / "kubeconfig"
    kubeconfig.write_text("apiVersion: v1\n")
    monkeypatch.setenv("PATH", path_with(bin_dir))
    monkeypatch.setenv("KUBECONFIG", str(kubeconfig))
    monkeypatch.setenv("POD_NODE", HERE)
    monkeypatch.delenv("FAKE_RUNS_ON", raising=False)
