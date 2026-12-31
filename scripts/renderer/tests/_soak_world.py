"""One fixture promotion for the soak Job's tests: authelia changed and sonarr did not.

`World` holds the cluster and Prometheus the script reads, T0 is fixed, and the clock moves
only when the script sleeps. `run` drives `flux_soak.main` over it.
"""

import copy
import hashlib
import http.server
import io
import json
import re
import tarfile
import threading
from collections.abc import Callable
from datetime import UTC, datetime

import flux_soak

WORKLOAD_RULES = {
    "homelab:deployment_service:info": ("Deployment", "deployment"),
    "homelab:daemonset_service:info": ("DaemonSet", "daemonset"),
}

R, OTHER = "a" * 40, "b" * 40
# kube-state-metrics' series for `homelab`'s artifact revisions, as Prometheus selects it.
STORES = re.escape(
    'gotk_resource_info{customresource_kind="OCIRepository",'
    'exported_namespace="flux-system",name="homelab"}'
)
# The `prod@sha256:` revision of `homelab`'s artifact, which names no commit.
ARTIFACT = "prod@sha256:" + "0" * 64
# The base's artifact, as `last-good` names it and as `homelab` named it.
LAST_GOOD = "last-good@sha256:" + "2" * 64
BASE_ARTIFACT = "prod@sha256:" + "2" * 64
T0 = 1_800_000_000.0
SCRAPE = 30
SERVICES = {
    "authelia": {"for": 300, "namespaces": ["authelia"]},
    "sonarr": {"for": 3600, "namespaces": ["media"]},
}
# W, which every soak waits, and the longest a pending alert can hold one that judges sonarr.
W = flux_soak.SCRAPE_AND_EVAL_SECONDS
LONGEST = 3600 + flux_soak.SCRAPE_AND_EVAL_SECONDS


def iso(at: float) -> str:
    return datetime.fromtimestamp(at, UTC).isoformat().replace("+00:00", "Z")


def tarball(digests) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        data = json.dumps(digests).encode()
        info = tarfile.TarInfo("digests.json")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def source(
    name: str,
    revision: str | None,
    data: bytes,
    verified: bool = True,
    updated: float = T0,
    artifact: str = ARTIFACT,
) -> dict:
    """The OCIRepository `name` at `revision`, with no artifact at all when it is None."""
    obj = {
        "metadata": {"name": name, "generation": 1},
        "status": {
            "observedGeneration": 1,
            "conditions": [
                {"type": "Ready", "status": "True"},
                {"type": "SourceVerified", "status": str(verified)},
            ],
            "artifact": {
                "revision": artifact,
                "metadata": {flux_soak.ORIGIN_KEY: f"master@sha1:{revision}"},
                "lastUpdateTime": iso(updated),
                "url": f"http://source-controller/{name}.tar.gz",
                "digest": f"sha256:{hashlib.sha256(data).hexdigest()}",
            },
        },
    }
    if revision is None:
        del obj["status"]["artifact"]
    return obj


def new_artifact(revision: str, first: float, last: float | None = None) -> dict:
    """source-controller's `NewArtifact` Event for `homelab`, folded over `first` to `last`."""
    return {
        "metadata": {"annotations": {"source.toolkit.fluxcd.io/revision": revision}},
        "reason": "NewArtifact",
        "involvedObject": {"kind": "OCIRepository", "name": "homelab"},
        "firstTimestamp": iso(first),
        "lastTimestamp": iso(first if last is None else last),
    }


def kustomization(
    name, revision=R, ready=True, depends=(), suspend=False, since: float | None = None
) -> dict:
    """The Kustomization `name`, whose Ready names no transition time when `since` is None."""
    condition = {"type": "Ready", "status": str(ready)}
    if since is not None:
        condition["lastTransitionTime"] = iso(since)
    return {
        "metadata": {"name": name},
        "spec": {"dependsOn": [{"name": d} for d in depends], "suspend": suspend},
        "status": {
            "lastAppliedOriginRevision": f"master@sha1:{revision}",
            "conditions": [condition],
        },
    }


def pod(namespace, name, created=T0 + 10, ready=T0 + 60, owner=("ReplicaSet", None)):
    kind, owner_name = owner
    return {
        "metadata": {
            "namespace": namespace,
            "name": name,
            "uid": name,
            "creationTimestamp": iso(created),
            "ownerReferences": [
                {"kind": kind, "name": owner_name or f"{name}-rs", "controller": True}
            ],
        },
        "status": {
            "conditions": [
                {"type": "Ready", "status": "True", "lastTransitionTime": iso(ready)}
            ],
            "containerStatuses": [{"name": "app", "restartCount": 0, "lastState": {}}],
        },
    }


def restart(p: dict, at: float) -> None:
    status = p["status"]["containerStatuses"][0]
    status["restartCount"] += 1
    status["lastState"] = {"terminated": {"finishedAt": iso(at)}}


class World:
    """One promotion's cluster and Prometheus, read through `reads()`."""

    def __init__(self):
        self.new = {"authelia": {"footprint": "2"}, "sonarr": {"footprint": "1"}}
        self.old = {"authelia": {"footprint": "1"}, "sonarr": {"footprint": "1"}}
        self.base_verified = True
        self.base_revision = OTHER
        self.homelab_revision = R
        # When source-controller last stored the artifact, which a restart moves past T0.
        self.homelab_updated = T0
        # `homelab`'s `NewArtifact` Events the API server lists; none survives by default.
        self.events = []
        # kube-state-metrics' reports of `homelab`'s artifact, each revision mapped to its scrape
        # times; Prometheus holds none by default.
        self.stores: dict[str, list[float]] = {}
        self.kustomizations = [
            kustomization("authelia"),
            kustomization("sonarr"),
            kustomization(flux_soak.SOAK),
            kustomization("homelab"),
        ]
        self.pods = {"authelia": [pod("authelia", "authelia-1")], "media": []}
        self.replicasets = {}
        self.forbidden = set()
        # Each path's queued errors, raised one per read before the path answers.
        self.api_errors = {}
        # Each query prefix's queued errors, raised one per matching query before it answers.
        self.query_errors = {}
        # Each PromQL query made, beside the time it was made.
        self.queries = []
        self.unmapped = set()
        # Each workload rule's series, as (kind, namespace, workload) mapped to its service.
        self.workload_services = {}
        self.ready_samples: Callable[[dict], list] | None = None
        self.scrape_gaps = []
        self.alerts = []
        self.pending_alerts = []
        self.active_at_t0 = []
        # The `metric` of each container in CrashLoopBackOff, and when its loop began.
        self.loops = []
        # Each namespace's ReplicaSets, as the API server lists them.
        self.replicaset_lists = {}
        # kube-state-metrics' reports of `last-good`'s artifact, each revision mapped to its times.
        self.last_good_stores = {"last-good@sha256:" + "1" * 64: [T0 - 3600]}
        # kube-state-metrics' reports of each Kustomization's readiness, as (time, `ready`).
        self.readiness: dict[str, list[tuple[float, str]]] = {}
        self.prometheus_started = T0 - 86400
        self.now = T0 + 100
        self.sleeps = []
        self.on_sleep = lambda world: None
        self.reads_of = []

    def _sources(self):
        new, old = tarball(self.new), tarball(self.old)
        self.artifacts = {
            "http://source-controller/homelab.tar.gz": new,
            "http://source-controller/last-good.tar.gz": old,
        }
        return [
            source("homelab", self.homelab_revision, new, updated=self.homelab_updated),
            source(
                "last-good",
                self.base_revision,
                old,
                self.base_verified,
                artifact=LAST_GOOD,
            ),
        ]

    def _pods(self):
        return [p for ps in self.pods.values() for p in ps]

    def api(self, path):
        self.reads_of.append(path)
        if self.api_errors.get(path):
            raise self.api_errors[path].pop(0)
        if path == flux_soak.OCIREPOSITORIES:
            return {"items": self._sources()}
        if path == flux_soak.KUSTOMIZATIONS:
            return {"items": copy.deepcopy(self.kustomizations)}
        if path.startswith("/api/v1/namespaces/flux-system/events?"):
            return {"items": copy.deepcopy(self.events)}
        if path.endswith("/pods"):
            return {"items": copy.deepcopy(self.pods.get(path.split("/")[4], []))}
        if path in self.forbidden:
            raise flux_soak.SoakError(f"{path}: HTTP 403")
        if "/replicasets?fieldSelector=metadata.name%3D" in path:
            named = path.rpartition("%3D")[2]
            listed = self.replicaset_lists.get(path.split("/")[5], [])
            return {"items": [rs for rs in listed if rs["metadata"]["name"] == named]}
        name = path.rsplit("/", 1)[1]
        owner = self.replicasets.get(name, {"kind": "Deployment", "name": name[:-3]})
        return {
            "metadata": {
                "ownerReferences": [{**owner, "controller": True}] if owner else []
            }
        }

    def _matrix(self, values_of):
        out = []
        for p in self._pods():
            meta = p["metadata"]
            labels = {"namespace": meta["namespace"], "pod": meta["name"]}
            values = values_of(p)
            if values:
                out.append({"metric": labels, "values": values})
        return out

    def query(self, promql, at):
        self.queries.append((promql, self.now))
        for prefix, errors in self.query_errors.items():
            if promql.startswith(prefix) and errors:
                raise errors.pop(0)
        if promql in WORKLOAD_RULES:
            kind, label = WORKLOAD_RULES[promql]
            return [
                {"metric": {"namespace": ns, label: name, "service": service}}
                for (k, ns, name), service in self.workload_services.items()
                if k == kind
            ]
        if re.fullmatch(STORES + r"\[\d+s\]", promql):
            labels = {"customresource_kind": "OCIRepository", "name": "homelab"}
            return [
                {
                    "metric": {**labels, "revision": revision},
                    "values": [[t, "1"] for t in times if at is None or t <= at],
                }
                for revision, times in self.stores.items()
            ]
        if promql.startswith('gotk_resource_info{customresource_kind="Kustomization"'):
            selected = re.search(r'name=~"(.*?)",ready!="Unknown"}\[(\d+)s\]$', promql)
            assert selected and at is not None
            return [
                {
                    "metric": {"name": name, "ready": ready},
                    "values": [
                        [t, "1"]
                        for t, state in reports
                        if state == ready and at - int(selected[2]) < t <= at
                    ],
                }
                for name, reports in self.readiness.items()
                if name in selected[1].split("|")
                for ready in ("True", "False")
            ]
        if promql.startswith("homelab:pod_service:info"):
            return [
                {
                    "metric": {
                        "namespace": p["metadata"]["namespace"],
                        "pod": p["metadata"]["name"],
                        "service": p["metadata"]["name"].rsplit("-", 1)[0],
                    }
                }
                for p in self._pods()
                if p["metadata"]["name"] not in self.unmapped
            ]
        if promql.startswith("kube_pod_status_ready_time"):
            default = lambda p: [[T0 + 70, str(T0 + 60)]]
            return self._matrix(self.ready_samples or default)
        if promql.startswith("kube_pod_container_status_restarts_total"):
            series = self._matrix(
                lambda p: [
                    [t, "0"]
                    for t in range(int(T0), int(self.now), SCRAPE)
                    if not any(lo <= t <= hi for lo, hi in self.scrape_gaps)
                ]
            )
            for s in series:
                s["metric"]["container"] = "app"
            return series
        if "CrashLoopBackOff" in promql:
            assert at is not None
            return [
                {"metric": m, "value": [at, "1"]}
                for m, since in self.loops
                if since <= at
            ]
        if promql.startswith("group by (revision) (last_over_time(gotk_resource_info"):
            reach = re.search(r"\[(\d+)s\]", promql)
            assert reach and at is not None
            return [
                {
                    "metric": {"revision": revision},
                    "value": [at, "1"],
                }
                for revision, times in self.last_good_stores.items()
                if any(at - int(reach[1]) < t <= at for t in times)
            ]
        if promql.startswith("ALERTS{") and at is not None:
            assert at == T0
            return [
                {"metric": {**m, "alertstate": state}, "value": [T0, "1"]}
                for m, state in self.active_at_t0
                if f'alertstate="{state}"' in promql or "alertstate=" not in promql
            ]
        if promql.startswith("ALERTS{"):
            return [
                {"metric": {**m, "alertstate": "firing"}, "value": [self.now, "1"]}
                for m, _ in self.alerts
            ]
        if promql.startswith("ALERTS_FOR_STATE"):
            return [
                {"metric": m, "value": [self.now, str(active)]}
                for m, active in self.alerts + self.pending_alerts
            ]
        raise AssertionError(promql)

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds
        self.on_sleep(self)

    def reads(self):
        return flux_soak.Reads(
            api=self.api,
            fetch=lambda url: self.artifacts[url],
            query=self.query,
            prometheus_start=lambda: self.prometheus_started,
            clock=lambda: self.now,
            sleep=self.sleep,
        )


def run(world, tmp_path, wait_seconds=600):
    services = tmp_path / "services.json"
    services.write_text(json.dumps(SERVICES))
    log = tmp_path / "termination-log"
    code = flux_soak.main(
        [
            "--revision",
            R,
            "--services",
            str(services),
            "--stabilise-seconds",
            "60",
            "--scrape-seconds",
            str(SCRAPE),
            "--wait-seconds",
            str(wait_seconds),
            "--prometheus",
            "http://prometheus:9090",
            "--termination-log",
            str(log),
        ],
        reads=world.reads(),
    )
    return code, log.read_text() if log.exists() else ""


class _Answers(http.server.BaseHTTPRequestHandler):
    """Answers with the status the path names and no body.

    `/reset` drops the connection, and `/cut` sends less than its `Content-Length`.
    """

    def do_GET(self):
        if self.path.startswith("/reset/"):
            self.close_connection = True
            return
        if self.path.startswith("/cut/"):
            self.send_response(200)
            self.send_header("Content-Length", "100")
            self.end_headers()
            self.wfile.write(b'{"data":')
            return
        self.send_response(int(self.path.split("/")[1]))
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format, *args):
        pass


def answered(tmp_path, answer: str) -> Exception:
    """The error `live_reads` raises when a real server answers `answer`: a status, `reset` or `cut`."""
    server = http.server.HTTPServer(("127.0.0.1", 0), _Answers)
    threading.Thread(target=server.handle_request, daemon=True).start()
    token = tmp_path / "token"
    token.write_text("t")
    url = f"http://127.0.0.1:{server.server_port}/{answer}"
    try:
        flux_soak.live_reads(url, str(token)).prometheus_start()
    except flux_soak.SoakError as err:
        return err
    finally:
        server.server_close()
    raise AssertionError(f"a {answer} answer raised nothing")


def alert(service="authelia", severity="critical", **labels):
    return {"alertname": "Down", "service": service, "severity": severity, **labels}
