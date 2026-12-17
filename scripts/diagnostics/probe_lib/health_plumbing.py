"""The cluster-plumbing checks `probe.py health` adds for the `coredns` and `longhorn` tags.

H1 hands CoreDNS and Longhorn to Flux and deletes the `setup/k3s` host tasks that checked them
after each apply (`docs/archive/host/h1-cluster-config-to-flux.md`). A rollout
verdict cannot see what those tasks saw, so each check moves here, keyed by deploy tag:

  - `coredns`: the `NodeHosts` key of ConfigMap `kube-system/coredns` is not empty,
    which the host task `Confirm NodeHosts survived the patch` checked. A cluster name and an
    upstream-only name resolve through the `kube-dns` Service, which the host task `Verify
    cluster DNS resolves through the configured upstream` checked. The second check catches a
    Corefile that loads but resolves wrongly.
  - `longhorn`: the live `longhorn` StorageClass carries the parameters of the class in
    ConfigMap `longhorn-system/longhorn-storageclass`. Parameters are immutable, and
    longhorn-manager creates the class but is not shown to replace a drifted one. After a
    parameter change the live class keeps the old values, and before this check nothing
    reported it.

`health.py` folds these in after a passing rollout, on the path where the tag resolves to a k8s
role. `coredns` resolves since H1.4 and `longhorn` since H1.5a, which added their
`k8s/roles/` roles.

A Corefile edit rolls no CoreDNS pod (the `coredns` role passes `manifests_rollout: ''`), so
the rollout verdict passes at once while the running pod still serves the previous Corefile.
The resolution check therefore waits until `COREFILE_SETTLE_S` after the last write of the
`Corefile` key before it digs, at most two minutes and only right after a change.

A NotFound on any object read here is a FAILED check, not a skip: each object is plumbing the
cluster cannot run without, so it exits 1 and never `PROBE_NOT_APPLICABLE`. Any other failed kubectl read raises `observability.Unreadable` through `read`.

Transport: each kubectl read takes 0.07-0.10s and each dig through `kube-dns` 0.01-0.02s.
Outside the settle wait the checks add
well under a second to a passing gate, so neither needs the cheap-signal-first shape `.claude/rules/python-layout.md`
asks of a slow source.
"""

import shutil
import socket
import subprocess
import time
from collections.abc import Callable, Mapping
from datetime import datetime

import yaml

from lib import observability
from lib import yaml_fast
from lib.kubectl import cluster_for_host, cluster_of, node_names

# Answered by CoreDNS's own `kubernetes` plugin, so it proves the cluster zone loads.
CLUSTER_NAME = "kubernetes.default.svc.cluster.local"
# Answered by Pi-hole's FTL alone and NXDOMAIN elsewhere, so an answer proves CoreDNS forwards to
# Pi-hole.
UPSTREAM_NAME = "pi.hole"
# dig bounds itself at 2 tries of 2s; the subprocess timeout only catches a hung binary.
DIG_FLAGS = ("+short", "+time=2", "+tries=2")
DIG_TIMEOUT_S = 15
# dig's exit code for "no reply from the server", which is CoreDNS failing, not dig.
DIG_NO_REPLY = 9

# A Corefile-only change rolls no pod, so a dig inside kubelet's sync plus `reload` (up to ~60s +
# 30s + 15s jitter) can be answered by the previous Corefile and read green for a broken forward.
COREFILE_SETTLE_S = 120
DIG_ATTEMPTS = 3
DIG_RETRY_S = 5

type Reader = Callable[[list[str]], Mapping | None]
type Check = Callable[[Reader], tuple[list[str], list[str]]]

STORAGECLASS = "longhorn"
STORAGECLASS_CM = ("longhorn-system", "longhorn-storageclass", "storageclass.yaml")


def dig(
    server: str,
    name: str,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    which: Callable[[str], str | None] = shutil.which,
) -> list[str]:
    """The answer lines dig prints for `name` asked of `server`, or [] when none came back.

    [] covers both an empty answer (NXDOMAIN exits 0 with nothing on stdout) and a server that
    never replied, because both mean the name did not resolve through `server`. `run` and
    `which` are the process boundary, injectable so a test needs no dig and no cluster.

    Raises:
        observability.Unreadable: dig is missing, could not run, or failed for its own reasons.
    """
    binary = which("dig")
    if binary is None:
        raise observability.Unreadable(
            "dig is not installed on this host (package dnsutils)"
        )
    argv = [binary, *DIG_FLAGS, f"@{server}", name]
    try:
        proc = run(argv, capture_output=True, text=True, timeout=DIG_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise observability.Unreadable(f"{' '.join(argv)} did not run: {exc}") from None
    if proc.returncode == DIG_NO_REPLY:
        return []
    if proc.returncode != 0:
        raise observability.Unreadable(
            f"{' '.join(argv)} exited {proc.returncode}: {proc.stderr.strip()[:300]}"
        )
    return [
        line.strip()
        for line in proc.stdout.splitlines()
        if line.strip() and not line.startswith(";")
    ]


def require_a_node_of_the_served_cluster(
    read: Reader, hostname: Callable[[], str] = socket.gethostname
) -> None:
    """Refuse to dig unless this host is a node of the cluster kubectl serves.

    The kubectl reads carry `lib.kubectl`'s cluster refusal, but dig does not: it reaches
    whichever CoreDNS this host's kube-proxy routes the ClusterIP to, and nothing at all from
    a host outside the cluster. Without this, a green answer could be about another cluster,
    and a red one about a host that cannot route a ClusterIP.

    Raises:
        observability.Unreadable: this host's cluster is unknown or differs from the served one.
    """
    served = cluster_of(node_names(read(["get", "nodes", "-o", "json"])))
    here = cluster_for_host(hostname())
    if here is None or here != served:
        raise observability.Unreadable(
            f"this host ({hostname()}) is a node of {here or 'no known cluster'}, and kubectl "
            f"serves {served or 'an unknown cluster'}; a dig through kube-dns from here would "
            "not read that cluster's CoreDNS. Run probe.py on a node of the gated cluster"
        )


def corefile_written_at(cm: Mapping | None) -> float | None:
    """When a manager last wrote the ConfigMap's `Corefile` key, as epoch seconds, or None.

    Read from `managedFields`, which needs `--show-managed-fields` on the read. Entries that
    touch only `NodeHosts` (k3s's node controller) are ignored: they change no Corefile.
    """
    stamps = [
        datetime.fromisoformat(m["time"]).timestamp()
        for m in ((cm or {}).get("metadata") or {}).get("managedFields") or []
        if isinstance(m, dict)
        and m.get("time")
        and "f:Corefile" in ((m.get("fieldsV1") or {}).get("f:data") or {})
    ]
    return max(stamps, default=None)


def _resolve_with_retries(
    resolve: Callable[[str, str], list[str]],
    ip: str,
    name: str,
    sleep: Callable[[float], None],
) -> list[str]:
    for attempt in range(DIG_ATTEMPTS):
        answer = resolve(ip, name)
        if answer or attempt == DIG_ATTEMPTS - 1:
            return answer
        sleep(DIG_RETRY_S)
    return []


def coredns(
    read: Reader,
    resolve: Callable[[str, str], list[str]] = dig,
    hostname: Callable[[], str] = socket.gethostname,
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[list[str], list[str]]:
    """(failures, notes) for CoreDNS: a non-empty `NodeHosts`, and both names resolving.

    A Corefile written less than `COREFILE_SETTLE_S` ago is waited out before the first dig,
    so the answer comes from the Corefile the ConfigMap holds. `clock` and `sleep` are
    injectable so a test waits for nothing.

    Raises:
        observability.Unreadable: a kubectl read failed, or `require_a_node_of_the_served_cluster`
            refused the dig.
    """
    failures, notes = [], []
    cm = read(
        [
            "get",
            "configmap",
            "coredns",
            "-n",
            "kube-system",
            "-o",
            "json",
            "--show-managed-fields",
        ]
    )
    hosts = ((cm or {}).get("data") or {}).get("NodeHosts") or ""
    if cm is None:
        failures.append("ConfigMap kube-system/coredns is MISSING")
    elif not hosts.strip():
        failures.append(
            "ConfigMap kube-system/coredns has an empty NodeHosts key — k3s's node "
            "controller writes it, and without it pods cannot resolve the node names"
        )
    else:
        notes.append(f"NodeHosts lists {len(hosts.strip().splitlines())} hosts")

    svc = read(["get", "service", "kube-dns", "-n", "kube-system", "-o", "json"])
    ip = ((svc or {}).get("spec") or {}).get("clusterIP")
    if not ip or ip == "None":
        failures.append(
            "Service kube-system/kube-dns is MISSING or has no clusterIP — no address "
            "to resolve through"
        )
        return failures, notes
    require_a_node_of_the_served_cluster(read, hostname)
    written = corefile_written_at(cm)
    if written is not None:
        wait = written + COREFILE_SETTLE_S - clock()
        if wait > 0:
            notes.append(
                f"waited {wait:.0f}s for the Corefile written {clock() - written:.0f}s ago "
                "to reach CoreDNS"
            )
            sleep(wait)
    for name in (CLUSTER_NAME, UPSTREAM_NAME):
        answer = _resolve_with_retries(resolve, ip, name, sleep)
        if answer:
            notes.append(f"{name} resolves through kube-dns {ip}: {', '.join(answer)}")
        else:
            failures.append(
                f"{name} did not resolve through kube-dns {ip} — the Corefile loads "
                "but does not answer it"
            )
    return failures, notes


def _declared_class(text: str | None) -> Mapping | None:
    """The StorageClass document in the ConfigMap's key, or None when it holds none."""
    try:
        docs = list(yaml_fast.safe_load_all(text or ""))
    except yaml.YAMLError:
        return None
    return next(
        (d for d in docs if isinstance(d, dict) and d.get("kind") == "StorageClass"),
        None,
    )


def _as_param(value: object) -> str:
    """A parameter value as the API server stores it: a string, or `<absent>`."""
    if value is None:
        return "<absent>"
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def parameter_diffs(
    live: Mapping[str, object], declared: Mapping[str, object]
) -> list[str]:
    """`key: live=..., ConfigMap=...` for every parameter whose value differs.

    An absent key and an empty string are different values: `fromBackup: ""` is declared.
    """
    return [
        f"{key}: live={_as_param(live.get(key))}, ConfigMap={_as_param(declared.get(key))}"
        for key in sorted(set(live) | set(declared))
        if _as_param(live.get(key)) != _as_param(declared.get(key))
    ]


def longhorn_storageclass(read: Reader) -> tuple[list[str], list[str]]:
    """(failures, notes) for the live `longhorn` class against the ConfigMap's class."""
    namespace, name, key = STORAGECLASS_CM
    live = read(["get", "storageclass", STORAGECLASS, "-o", "json"])
    cm = read(["get", "configmap", name, "-n", namespace, "-o", "json"])
    if live is None:
        return [f"StorageClass {STORAGECLASS} is MISSING"], []
    if cm is None:
        return [f"ConfigMap {namespace}/{name} is MISSING"], []
    declared = _declared_class((cm.get("data") or {}).get(key))
    if declared is None:
        return [f"ConfigMap {namespace}/{name}'s {key} key holds no StorageClass"], []
    diffs = parameter_diffs(
        live.get("parameters") or {}, declared.get("parameters") or {}
    )
    if diffs:
        return [
            f"StorageClass {STORAGECLASS}'s parameters differ from ConfigMap "
            f"{namespace}/{name}: {'; '.join(diffs)}. Parameters are immutable, so the fix "
            f"is an operator-only `kubectl delete storageclass {STORAGECLASS}`, which "
            "longhorn-manager recreates from the ConfigMap"
        ], []
    count = len(live.get("parameters") or {})
    return [], [
        f"StorageClass {STORAGECLASS} matches {namespace}/{name} ({count} parameters)"
    ]


CHECKS: dict[str, Check] = {"coredns": coredns, "longhorn": longhorn_storageclass}


def with_checks(
    tag: str, text: str, read: Reader, checks: Mapping[str, Check] = CHECKS
) -> tuple[str, int]:
    """(text, exit code) for the passing rollout verdict `text`, with `tag`'s check folded in.

    `read` is `health._read` bound to the gate's cluster and kubectl boundary. A failing check
    puts its own head line first, because the deploy notifier reads only the first line.
    """
    check = checks.get(tag)
    if check is None:
        return text, 0
    failures, notes = check(read)
    lines = [f"  FAILED: {f}" for f in failures] + [f"  {n}" for n in notes]
    if failures:
        head = f"{tag}: the plumbing check FAILED the gate after a healthy rollout"
        return "\n".join([head, *lines, text]), 1
    return "\n".join([text, *lines]), 0
