"""`probe.py health --docker <svc>`, and the direct-address lookups the arr probes need.

Two groups that both answer "reach this service directly": daniel-pi's Docker containers (the
only Docker host) and a k8s Service's ClusterIP for the cluster's own workloads.

WHAT "NOT FOUND" IS ALLOWED TO MEAN governs `format_health`'s two absence messages, and the
canonical statement of that rule is health.py's module docstring. A container daniel-pi's
inventory DECLARES and the host lacks is a failed deploy and must not skip; an undeclared name
is a block tag or a typo and is the only absence the notifier may skip. Read that paragraph
before rewording either message.
"""

from pathlib import Path

# Use `core.<name>` for anything tests monkeypatch: a `from core import` binds a snapshot the patch
# never reaches.
from diagnostics.probe_lib import core
from lib import observability

from lib.exit_codes import PROBE_NOT_APPLICABLE
from lib.inventory_lists import PI_HOST, PI_HOST_VARS, pi_entries_in
from lib.kubectl import DEFAULT_CLUSTER, kubectl


def inspect_argv(container: str) -> list[str]:
    return ["docker", "inspect", container]


# DECIDED: the ClusterIP pair below stays here, not in health_kubectl.py. `k8s_service_ip_args`
# and `resolve_service_ip` are kubectl by transport but Docker by role — they answer the
# question a container's `docker inspect` IP once answered ("reach this service directly,
# bypassing Traefik and Authelia") for the workloads that left the Pi. Moving them would split
# that pair across two modules and falsify health_kubectl.py's invariant: it imports no sibling
# and runs no command, so every argument shape the gate depends on is assertable without a
# cluster, while `resolve_service_ip` runs a command through `lib.kubectl` and imports `core`.
# The module NAME is what misleads a reader here, not the grouping. Enforced by
# test_probe_health.py::
# test_health_kubectl_imports_nothing_so_its_argv_shapes_need_no_cluster.
def k8s_service_ip_args(service: str, namespace: str) -> list[str]:
    """The kubectl arguments for a Service's ClusterIP.

    For apps (arr) that must be reached directly rather than through k8s_endpoint.
    """
    return [
        "-n",
        namespace,
        "get",
        "service",
        service,
        "-o",
        "jsonpath={.spec.clusterIP}",
    ]


# DECIDED: `starting` with FailingStreak 0 passes the gate rather than polling until it
# settles. A deploy recreates the container, so the gate reads it before its healthcheck has
# completed a single probe and Docker reports `starting` — which failed the gate on a correct
# deploy. Polling instead is not available here: `deploy_detach_notify.PROBE_TIMEOUT_S`
# capped one `probe.py health` run at 30s, and daniel-pi sets `container_healthcheck_interval:
# 60s`, so no bounded poll inside that budget could reach the first probe result. M6 B-1 raised
# the cap to 300s for the k8s alert plane; this ruling was not reopened then. What bounds the
# pass is Docker's own state machine: `starting` ends at the first probe result, so the window
# is about one interval, and a probe that has actually failed leaves a non-zero FailingStreak,
# which still fails here. An `unhealthy` container and a `starting` one with a failing streak
# are unaffected.
def format_health(
    data: list[dict] | None, container: str, declared: bool = False
) -> tuple[str, int]:
    """Summarize a container's state + healthcheck from `docker inspect` output.

    Pure: takes the parsed JSON list and returns (text, exit_code). exit_code is 0
    only when the container is running and (has no healthcheck, is healthy, or is still
    inside the startup window described above) — so `probe.py health <svc>` is usable as a
    post-deploy gate.

    `declared` says whether daniel-pi's inventory lists a Docker service by this name;
    `run_health` resolves it. It splits the two situations an absent container can mean, which
    a single "not found" message conflated: a declared service that is missing is a deploy that
    failed and must fail the gate, while an undeclared name is a block tag or a typo and is the
    only one the notifier may skip.
    """
    if not data:
        if declared:
            return (
                f"{container}: MISSING — {PI_HOST}'s inventory declares this service and the "
                "host has no such container, so the deploy did not create it",
                1,
            )
        return (
            f"{container}: not found, and not a declared service on any host "
            "(nothing to health-check)",
            PROBE_NOT_APPLICABLE,
        )
    state = data[0].get("State") or {}
    status = state.get("Status", "unknown")
    restarts = data[0].get("RestartCount", 0)
    health = state.get("Health")
    if health:
        hstatus = health.get("Status", "unknown")
        streak = health.get("FailingStreak", 0)
        line = f"{container}: {status}, health={hstatus}, restarts={restarts}"
        if hstatus != "healthy":
            line += f" — failing streak {streak}"
            log = health.get("Log") or []
            last = (log[-1].get("Output") or "").strip().splitlines() if log else []
            if last:
                line += f"; last check: {last[-1][:160]}"
        settling = hstatus == "starting" and not streak
        if settling:
            line += (
                " — startup window, no probe has completed yet "
                "(not a failure; re-run to see the settled verdict)"
            )
        return (
            line,
            0 if status == "running" and (hstatus == "healthy" or settling) else 1,
        )
    return (
        f"{container}: {status} (no healthcheck), restarts={restarts}",
        0 if status == "running" else 1,
    )


def resolve_service_ip(name: str, cluster: str = DEFAULT_CLUSTER) -> str:
    """A workload's k8s Service ClusterIP.

    The k8s replacement for `docker inspect`ing a container's bridge IP. A ClusterIP is
    stable across pod restarts and redeploys, so this does not reintroduce
    the hand-copied-IP staleness the docker lookup existed to avoid. Callers reach the
    Service directly rather than through k8s_endpoint, which would put Traefik and Authelia
    in front of an API path that has no bypass rule.
    """
    ns = core.k8s_namespace()
    out = kubectl(cluster, *k8s_service_ip_args(name, ns))
    if out.returncode != 0:
        raise observability.Unreadable(
            f"kubectl get service {name} failed: {out.stderr.strip()}"
        )
    ip = out.stdout.strip()
    if not ip:
        raise SystemExit(f"{name} has no ClusterIP (does the Service exist?)")
    return ip


def service_name_pin(name: str, port: int, ip: str) -> tuple[str, str]:
    """A Service's cluster DNS name, and a curl `--resolve` pin that sends it to `ip`.

    A request to the bare ClusterIP carries the IP as its Host header, which an app with a
    host allowlist (Sonarr and Prowlarr's Allowed Hosts) answers with a 400. The pin keeps the
    direct ClusterIP hop while the Host names the Service, as an in-cluster caller's does.

    Returns:
        (host, pin): the name to put in the URL, and the `host:port:ip` pin for curl.
    """
    host = f"{name}.{core.k8s_namespace()}.svc.cluster.local"
    return host, f"{host}:{port}:{ip}"


def declared_on_pi(container: str, host_vars: Path | None = None) -> bool:
    """Does daniel-pi's inventory declare a Docker service by this name?

    The Pi is the only Docker host left, so its `compose_services` is the whole population an
    absent container can be measured against. A host_vars file that lacks the key raises, as
    `pi_entries_in` does, and is not read as a skip.

    Args:
        container: The service name an absent container was asked about.
        host_vars: The inventory file to read, defaulting to `PI_HOST_VARS`. A parameter
            rather than a module global so the unreadable-inventory case is exercised by
            passing a path, not by patching this module — a patch would pin the name here and
            break the moment it moved. The default resolves per call rather than in the
            signature, so rebinding `PI_HOST_VARS` on the module still reaches this.
    """
    import yaml

    path = host_vars or PI_HOST_VARS
    try:
        data = yaml.safe_load(path.read_text())
    except OSError, yaml.YAMLError:
        # Fail closed: an unreadable inventory must not turn a missing container into a skip.
        return True
    return container in {entry["name"] for entry in pi_entries_in(data)}
