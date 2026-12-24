"""Throwaway: is a pod Ready while its second container crash-loops, and does the retry loop fix it."""

import copy
import json
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))

from _k8s_render import host_context, rendered_role_docs  # noqa: E402

NS = "homelab"
CTX = host_context()
IMAGE = CTX["crowdsec_k8s_image"]
WEB = (
    "import signal,os,http.server as h;"
    "signal.signal(15,lambda *a:os._exit(0));"
    "h.ThreadingHTTPServer(('',8080),h.SimpleHTTPRequestHandler).serve_forever()"
)
LIVENESS = {
    "exec": {"command": ["cscli", "lapi", "status"]},
    # The role's 120/60/10, shortened so the kills land inside the watch.
    "initialDelaySeconds": 10,
    "periodSeconds": 10,
    "timeoutSeconds": 5,
}
T0 = time.monotonic()


def say(text):
    print(f"[{time.monotonic() - T0:6.0f}s] {text}", flush=True)


def kubectl(*args, stdin=None, check=True):
    done = subprocess.run(
        ["kubectl", "-n", NS, *args], input=stdin, text=True, capture_output=True
    )
    if check and done.returncode:
        raise SystemExit(f"kubectl {args}: {done.stderr}")
    return done.stdout


def apply(doc):
    kubectl("apply", "-f", "-", stdin=json.dumps(doc))


def web(mounts=()):
    return {
        "name": "web",
        "image": "docker.io/library/python:3.13-alpine",
        "command": ["python3", "-c", WEB],
        "readinessProbe": {"httpGet": {"path": "/", "port": 8080}, "periodSeconds": 2},
        "volumeMounts": list(mounts),
    }


def ship(name, spec):
    apply(
        {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {"name": name},
            "spec": {"selector": {"app": name}, "ports": [{"port": 8080}]},
        }
    )
    apply(
        {
            "apiVersion": "v1",
            "kind": "Pod",
            "metadata": {"name": name, "labels": {"app": name}},
            "spec": spec,
        }
    )


def reader_pod(role):
    """The host role's rendered pod with its app replaced by a web server."""
    spec = None
    for _role, _name, doc in rendered_role_docs(role):
        if doc["kind"] == "Secret" and doc["metadata"]["name"] == f"{role}-crowdsec":
            doc["stringData"]["AGENT_PASSWORD"] = "scratch"
            doc["metadata"] = {"name": doc["metadata"]["name"]}
            apply(doc)
        if doc["kind"] == "Deployment" and doc["metadata"]["name"] == role:
            spec = doc["spec"]["template"]["spec"]
    [agent] = [c for c in spec["containers"] if c["name"] == "crowdsec-agent"]
    [log] = [m for m in agent["volumeMounts"] if m.get("readOnly")]
    log = {"name": log["name"], "mountPath": log["mountPath"]}
    return {
        "securityContext": spec["securityContext"],
        "enableServiceLinks": False,
        "initContainers": [
            c for c in spec["initContainers"] if c["name"].startswith("crowdsec-")
        ],
        "containers": [web([log]), agent],
        "volumes": [
            v
            for v in spec["volumes"]
            if v["name"].startswith("crowdsec-") or v["name"] == log["name"]
        ],
    }


def variant(spec, *, loop=True, liveness=False, dns=True):
    spec = copy.deepcopy(spec)
    agent = spec["containers"][1]
    if not loop:
        del agent["command"]
    if liveness:
        agent["livenessProbe"] = LIVENESS
    if not dns:
        spec["dnsPolicy"] = "None"
        spec["dnsConfig"] = {"nameservers": ["127.0.0.1"]}
    return spec


SEEN = {}
STATS = {}


def sample():
    pods = json.loads(kubectl("get", "pods", "-o", "json"))["items"]
    slices = json.loads(kubectl("get", "endpointslices", "-o", "json"))["items"]
    serving = {}
    for item in slices:
        service = item["metadata"]["labels"].get("kubernetes.io/service-name")
        serving[service] = sum(
            bool(e["conditions"].get("ready")) for e in item.get("endpoints") or []
        )
    for pod in pods:
        name = pod["metadata"]["name"]
        ready = {c["type"]: c["status"] for c in pod["status"].get("conditions", [])}
        statuses = pod["status"].get("containerStatuses", [])
        second = [c for c in statuses if c["name"] != "web"]
        if not second or ready.get("Initialized") != "True":
            continue
        [state] = second[0]["state"].items()
        row = (
            ready.get("Ready"),
            serving.get(name),
            state[0] + ":" + str(state[1].get("reason", "")),
            second[0]["restartCount"],
        )
        stats = STATS.setdefault(name, {"samples": 0, "ready": 0, "no_endpoint": 0})
        stats["samples"] += 1
        stats["ready"] += row[0] == "True"
        stats["no_endpoint"] += not row[1]
        stats["restarts"] = row[3]
        if SEEN.get(name) != row:
            SEEN[name] = row
            say(
                f"{name}: Ready={row[0]} endpoints={row[1]} second={row[2]} restarts={row[3]}"
            )


def watch(seconds, until=None):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        sample()
        if until and until():
            return True
        time.sleep(2)
    return False


def engine_up():
    ship(
        "crowdsec",
        {
            "containers": [
                {
                    "name": "engine",
                    "image": IMAGE,
                    "env": [
                        {"name": "DISABLE_AGENT", "value": "true"},
                        {"name": "DISABLE_ONLINE_API", "value": "true"},
                    ],
                    "readinessProbe": {
                        "httpGet": {"path": "/health", "port": 8080},
                        "periodSeconds": 2,
                    },
                    "volumeMounts": [
                        {"name": "data", "mountPath": "/var/lib/crowdsec/data"}
                    ],
                }
            ],
            "volumes": [{"name": "data", "emptyDir": {}}],
        },
    )
    kubectl("wait", "pod/crowdsec", "--for=condition=Ready", "--timeout=180s")
    for machine in CTX["crowdsec_k8s_sidecar_agents"].values():
        kubectl(
            "exec", "crowdsec", "--", "cscli", "machines", "add", machine,
            "--password", "scratch", "-f", "/dev/null", "--force",
        )  # fmt: skip
    say("engine up, both machines registered")


def metrics(pod):
    code = (
        "import urllib.request as u;"
        "print(u.urlopen('http://127.0.0.1:6060/metrics',timeout=3).read().decode())"
    )
    return kubectl("exec", pod, "-c", "web", "--", "python3", "-c", code, check=False)


def heartbeats():
    rows = json.loads(
        kubectl("exec", "crowdsec", "--", "cscli", "machines", "list", "-o", "json")
    )
    return {r["machineId"]: r.get("last_heartbeat") for r in rows}


READERS = ("traefik-new", "authelia-new")
LINE = {
    "ClientHost": "203.0.113.9",
    "ClientAddr": "203.0.113.9:1",
    "DownstreamStatus": 404,
    "RequestMethod": "GET",
    "RequestPath": "/x",
    "RequestProtocol": "HTTP/1.1",
    "RequestHost": "a.example",
    "request_User-Agent": "x",
    "Duration": 1,
    "DownstreamContentSize": 1,
}


def failures(name):
    log = kubectl("logs", name, "-c", "crowdsec-agent")
    print(f"{name}: {log.count('starting it again')} logged failures", flush=True)
    print("\n".join(log.splitlines()[-6:]), flush=True)


def time_delete(name):
    start = time.monotonic()
    kubectl("delete", "pod", name)
    print(f"DELETE {name}: {time.monotonic() - start:.1f}s", flush=True)


def failing():
    """Every reader's start fails for the whole watch."""
    traefik, authelia = reader_pod("traefik"), reader_pod("authelia")
    ship(
        "bare-exit1",
        {
            "containers": [
                web(),
                {
                    "name": "second",
                    "image": "docker.io/library/python:3.13-alpine",
                    "command": ["sh", "-c", "exit 1"],
                },
            ]
        },
    )
    ship("traefik-old-nodns", variant(traefik, loop=False, dns=False))
    ship("traefik-new-nodns", variant(traefik, dns=False))
    ship("authelia-new-nodns", variant(authelia, dns=False))
    ship("traefik-loop-probe-noengine", variant(traefik, liveness=True))
    watch(6 * 60)
    for name in ("traefik-new-nodns", "authelia-new-nodns"):
        failures(name)
        time_delete(name)


def recovering():
    """The engine arrives late, leaves, and comes back."""
    for role in ("traefik", "authelia"):
        ship(f"{role}-new", variant(reader_pod(role)))
    watch(100)
    engine_up()
    up = watch(240, lambda: all("cs_info" in metrics(p) for p in READERS))
    say(f"both readers serve metrics: {up}")
    for name in READERS:
        failures(name)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    line = json.dumps({**LINE, "time": stamp, "StartUTC": stamp})
    kubectl(
        "exec", "traefik-new", "-c", "web", "--", "sh", "-c",
        f"echo '{line}' >> /var/log/traefik/access.log",
    )  # fmt: skip
    time.sleep(10)
    for row in metrics("traefik-new").splitlines():
        if row.startswith(("cs_filesource_hits", "cs_parser_hits")):
            print("METRIC", row, flush=True)
    say("engine gone")
    kubectl("delete", "pod", "crowdsec", "--grace-period=1")
    watch(150)
    engine_up()
    back = datetime.now(timezone.utc).isoformat()
    watch(100)
    print("ENGINE BACK", back, "HEARTBEATS", json.dumps(heartbeats()), flush=True)
    for name in READERS:
        failures(name)
        time_delete(name)


kubectl("create", "namespace", NS)
time.sleep(5)
{"failing": failing, "recovering": recovering}[sys.argv[1]]()
print("FINAL", json.dumps(STATS), flush=True)
