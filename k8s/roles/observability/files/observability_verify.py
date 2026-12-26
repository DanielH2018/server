"""observability's verify Job: the OTLP hostPort is pinned, and Prometheus loaded its config.

`k8s/roles/observability/builder.py:verify` builds the Job, and the renderer emits it into `observability-verify`
(target slice D5). It replaces the role's former "Read back the OTLP listener's bind address"
and "Fail if the OTLP receiver is not pinned to loopback" tasks.

The collector receives prompts and responses verbatim, and Claude Code on the host reaches it
through a hostPort. A hostPort with no `hostIP` binds every node address, which publishes the
receiver to the whole LAN behind a green rollout. So the Job reads the live DaemonSet and
fails unless every hostPort it declares carries the expected `hostIP`. A DaemonSet with no
hostPort at all fails too: the check would have no subject, and Claude Code could not reach
the receiver either.

The Job reads the API server with its ServiceAccount token, through `flux_job_kube`. Its
Role grants `get` on the one DaemonSet and nothing else, and the API server's CA reaches
`urlopen` through `SSL_CERT_FILE`, which the Job sets.

Prometheus reloads `prometheus.yml` in place, so no rollout shows that a config edit took
effect. A refused config leaves the pod Ready on the old one. The rendered config carries
`PROMETHEUS_CONFIG_MARKER`, a digest of itself, and the Job reads the running config until it
holds that marker and the last reload succeeded. A reload success alone proves nothing: it may
be the old config's. A failure alone proves nothing either: it may be left from the config this
one replaces. So the Job waits out kubelet's ConfigMap sync and the reload interval, and fails
only at the end of `RELOAD_WAIT_SECONDS`. It dials the Prometheus Service, which the
observability baseline admits its own namespace to.

Inputs come from the Job's environment: `OTLP_NAMESPACE`, `OTLP_DAEMONSET`, `OTLP_HOST_IP`,
`PROMETHEUS_URL` and `PROMETHEUS_CONFIG_MARKER`. `OBSERVABILITY_RENDER_DIGEST8` is in the spec
only to rename the Job, and the script prints it. Exit 0 when both checks pass, 1 otherwise.

Run: python3 observability_verify.py (in the Job; it takes no arguments but --help)
     uv run pytest k8s/roles/observability/tests/test_observability_verify.py
"""

import functools
import json
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path

from flux_job_connect import open_url
from flux_job_kube import Kube
from flux_job_verify import TIMEOUT, Failed, main

API = "https://kubernetes.default.svc"
TOKEN_FILE = "/var/run/secrets/kubernetes.io/serviceaccount/token"
# Kubelet syncs a mounted ConfigMap about once a minute and --config.auto-reload looks every
# 30s, so a new config is loaded within about 3 minutes of the apply.
RELOAD_WAIT_SECONDS = 300
RELOAD_POLL_SECONDS = 10


def read_daemonset(namespace: str, name: str, kube: Kube) -> dict:
    """The live DaemonSet `namespace/name`, parsed.

    Raises:
        Failed: The API server answered anything but 200.
    """
    status, body = kube.call(
        "GET", f"/apis/apps/v1/namespaces/{namespace}/daemonsets/{name}"
    )
    if status != 200:
        raise Failed(f"reading daemonset {namespace}/{name} answered HTTP {status}")
    return body


def host_ports(daemonset: dict) -> list[tuple[str, int, str]]:
    """(container, hostPort, hostIP) for every port in the pod template that sets a hostPort.

    A port with no `hostIP` reads as the empty string, the every-address bind.
    """
    spec = daemonset.get("spec", {}).get("template", {}).get("spec", {})
    return [
        (container.get("name", "?"), int(port["hostPort"]), port.get("hostIP", ""))
        for container in spec.get("containers") or []
        for port in container.get("ports") or []
        if port.get("hostPort")
    ]


def check(daemonset: dict, expected_ip: str) -> list[str]:
    """One report line per pinned hostPort.

    Raises:
        Failed: No hostPort is declared, or one binds an address other than `expected_ip`.
    """
    ports = host_ports(daemonset)
    if not ports:
        raise Failed(
            "the DaemonSet declares no hostPort, so nothing pins the OTLP receiver and the "
            "host cannot reach it"
        )
    unpinned = [p for p in ports if p[2] != expected_ip]
    if unpinned:
        listed = ", ".join(
            f"{name}:{port} bound to {ip or '0.0.0.0'}" for name, port, ip in unpinned
        )
        raise Failed(
            f"OTLP receiver NOT pinned to {expected_ip}: {listed}. The receiver carries "
            "prompts and responses verbatim and must not be reachable off the node."
        )
    return [f"pinned: {name}:{port} on {ip}" for name, port, ip in ports]


def running_config(url: str) -> tuple[str, bool]:
    """The YAML the Prometheus at `url` runs, and whether its last reload succeeded.

    Raises:
        Exception: It did not answer with both: a refused connect, an error status or a
            body with neither field.
    """

    def field(path: str, name: str) -> object:
        with open_url(f"{url}{path}", timeout=TIMEOUT, retry_seconds=0) as response:
            return json.load(response)["data"][name]

    config = field("/api/v1/status/config", "yaml")
    succeeded = field("/api/v1/status/runtimeinfo", "reloadConfigSuccess")
    return str(config), succeeded is True


def await_config(
    read: Callable[[], tuple[str, bool]],
    marker: str,
    *,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> str:
    """Wait until `read()` returns a config holding `marker` whose reload succeeded.

    Two reads in a row must pass. Prometheus shows the new config before it has applied the
    scrape and rule parts of it, and records the reload's result after them.

    Raises:
        Failed: No two reads in a row passed within `RELOAD_WAIT_SECONDS`.
    """
    deadline = clock() + RELOAD_WAIT_SECONDS
    passes = 0
    while True:
        try:
            config, succeeded = read()
        except Exception as err:
            passes, state = 0, f"Prometheus did not answer ({err})"
        else:
            loaded = marker in config
            passes = passes + 1 if loaded and succeeded else 0
            state = (
                f"the running config {'holds' if loaded else 'does not hold'} the marker and "
                f"the last reload {'succeeded' if succeeded else 'failed'}"
            )
        if passes == 2:
            return f"loaded: Prometheus runs the config marked {marker}"
        if passes == 0 and clock() >= deadline:
            raise Failed(
                f"Prometheus did not load the config marked {marker} within "
                f"{RELOAD_WAIT_SECONDS}s: {state}. "
                "`kubectl -n observability logs deploy/prometheus` names what it refused."
            )
        sleep(RELOAD_POLL_SECONDS)


def run(
    env: Mapping[str, str],
    read: Callable[[str, str], dict],
    prometheus: Callable[[], tuple[str, bool]],
) -> list[str]:
    """Check the DaemonSet `read(namespace, name)` returns, then wait for the config.

    Raises:
        Failed: A read or a check failed.
    """
    daemonset = read(env["OTLP_NAMESPACE"], env["OTLP_DAEMONSET"])
    return [
        f"verifying observability's render {env.get('OBSERVABILITY_RENDER_DIGEST8', 'unknown')}",
        *check(daemonset, env["OTLP_HOST_IP"]),
        await_config(prometheus, env["PROMETHEUS_CONFIG_MARKER"]),
    ]


def _run_in_pod(env: Mapping[str, str]) -> list[str]:
    kube = Kube(API, Path(TOKEN_FILE).read_text().strip())
    return run(
        env,
        functools.partial(read_daemonset, kube=kube),
        functools.partial(running_config, env["PROMETHEUS_URL"]),
    )


if __name__ == "__main__":
    sys.exit(main("observability-verify", __doc__, _run_in_pod))
