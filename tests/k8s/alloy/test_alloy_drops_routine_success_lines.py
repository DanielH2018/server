"""The rendered Alloy drops of routine lines: health checks, probes and idle controllers.

A drop fails silently in both directions, so each case is a real line shape that must drop or
must ship. Addresses and names in the lines are documentation values.
"""

import pytest

from lib import yaml_fast
from lib.json_types import as_object
from lib.repo_paths import K8S_ROLES
from _alloy_pods_pipeline import dropped_by

_FLUX = ("manager", "flux-system")
_CROWDSEC = ("crowdsec", "homelab")
_ACCESS_LOG = ("access-log-rotate", "homelab")
_ZOT = ("zot", "homelab")
_LOKI = ("loki", "observability")
_ZOT_WRITER = str(
    as_object(
        yaml_fast.safe_load((K8S_ROLES / "zot" / "defaults" / "main.yml").read_text()),
        "zot defaults",
    )["zot_k8s_writer_user"]
)
_NO_DELETION = "deletion is not available for this tenant"

_KUSTOMIZATION = (
    '"controller":"kustomization","controllerGroup":"kustomize.toolkit.fluxcd.io",'
    '"controllerKind":"Kustomization","Kustomization":{"name":"soak","namespace":"flux-system"},'
    '"namespace":"flux-system","name":"soak","reconcileID":"ed43c7ac-1c5e-447c-8889-1cfda51fc092"'
)
_EVENT_OBJECT = (
    '"eventInvolvedObject":{"kind":"Kustomization","namespace":"flux-system","name":"soak",'
    '"uid":"644673c7-a25c-4650-8526-73c5f557db04","apiVersion":"kustomize.toolkit.fluxcd.io/v1",'
    '"resourceVersion":"55382812"}'
)


def _flux(msg: str, level: str = "info", tail: str = _KUSTOMIZATION) -> str:
    return f'{{"level":"{level}","ts":"2026-11-19T13:52:21.151Z","msg":"{msg}",{tail}}}'


def _event(message: str) -> str:
    return (
        '{"level":"info","ts":"2026-11-19T13:52:21.152Z","logger":"event-server",'
        f'"msg":"dispatching event",{_EVENT_OBJECT},"message":"{message}"}}'
    )


def _apply(output: str) -> str:
    return _flux(
        "server-side apply completed", tail=f'{_KUSTOMIZATION},"output":{{{output}}}'
    )


def _lapi(request: str, status: int) -> str:
    return (
        'time="2026-11-19T07:45:01-06:00" level=info msg="10.42.0.238 - '
        f'[Thu, 19 Nov 2026 07:45:01 CST] \\"{request} HTTP/1.1 {status} 34.2ms '
        '\\"crowdsec/v1.8.2-3d369d64-docker\\" \\"" module=lapi'
    )


def _waf_skip(level: str = "info") -> str:
    return (
        f'time="2026-11-19T07:58:46-06:00" level={level} msg="203.0.113.7 is allowlisted by '
        "203.0.113.7 from remote-ips (authenticated session seen 2026-11-16), skipping WAF "
        'processing" module=acquisition.appsec name=k8s-traefik-appsec '
        "request_uuid=2a17cbdb-d681-445f-8b10-bb2c709d3d88 type=appsec"
    )


def _access(method: str, path: str) -> str:
    return (
        '{"ClientHost":"203.0.113.7","DownstreamStatus":200,"Duration":4100000,'
        f'"RequestHost":"auth.example.com","RequestMethod":"{method}","RequestPath":"{path}"}}'
    )


def _zot(method: str, status: int, level: str = "info", user: str | None = None) -> str:
    username = f'"username":"{user}",' if user else ""
    return (
        f'{{"time":"2026-12-28T15:15:12.9Z","level":"{level}","message":"HTTP API",'
        f'"module":"http",{username}"component":"session","clientIP":"10.42.0.9:49637",'
        f'"method":"{method}","path":"/v2/ghcr/example/app/manifests/sha-615ea0b4f97f",'
        f'"statusCode":{status},"latency":"0s","bodySize":1093,'
        '"headers":{"User-Agent":["Wget"]},"goroutine":1264}'
    )


def _zot_event(message: str, module: str) -> str:
    return (
        f'{{"time":"2026-12-28T15:14:55.3Z","level":"info","message":"{message}",'
        f'"module":"{module}","goroutine":221}}'
    )


def _zot_login(identity: str) -> str:
    return (
        '{"time":"2026-12-30T20:00:05.2Z","level":"info","message":"user profile successfully '
        f'set","identity":"{identity}","caller":"zotregistry.dev/zot/v2/pkg/api/authn.go:269",'
        '"goroutine":344264}'
    )


def _zot_gc(message: str) -> str:
    return (
        f'{{"time":"2026-12-30T17:31:13.2Z","level":"warn","message":"{message}",'
        '"error":"blob not found: storage object or path is missing: local: Path not found",'
        '"repository":"lscr/example/app","goroutine":197}'
    )


def _loki(level: str, err: str) -> str:
    return (
        f"level={level} ts=2026-12-30T19:59:58.1Z caller=gennumber_loader.go:136 "
        f'msg="error loading cache generation numbers" err="{err}"'
    )


def _probe(path: str, status: int = 200) -> str:
    return f'10.42.0.9 - - [31/Dec/2026 00:04:17] "GET {path} HTTP/1.1" {status} -'


def _kube_probe(agent: str = "kube-probe/1.37", status: int = 200) -> str:
    return (
        "10.42.0.1 - - [31/Dec/2026:00:04:25 +0000] "
        f'"GET / HTTP/1.1" {status} 20856 "-" "{agent}"'
    )


def _authelia(url: str, ip: str = "10.42.0.9", who: str = r"\u003canonymous\u003e"):
    return (
        f'{{"level":"info","method":"GET","msg":"Access to {url} (method GET) is not '
        f"authorized to user {who}, responding with status code 302 with location redirect "
        f'to https://auth.example.com/?rd=x","path":"/api/authz/forward-auth",'
        f'"remote_ip":"{ip}","time":"2026-12-30T18:02:36-06:00"}}'
    )


def _access_401(router: str, ip: str = "10.42.0.9") -> str:
    return (
        f'{{"ClientHost":"{ip}","DownstreamStatus":401,"Duration":3823389,'
        f'"RequestMethod":"GET","RequestPath":"/","RouterName":"{router}"}}'
    )


def _tempo(err: str) -> str:
    return (
        "level=error ts=2026-12-31T00:01:02.3Z caller=backend_worker.go:210 "
        f'msg="error calling scheduler" err="{err}" backoff=1m0s'
    )


def _redis(text: str, level: str = "*") -> str:
    return f"1:M 30 Dec 2026 23:55:16.050 {level} {text}"


_AUTHELIA = ("authelia", "homelab")
_TEMPO = ("tempo", "observability")
_REDIS = ("redis", "homelab")
_MQTT = ("mosquitto", "homelab")
_APP = ("artifacts", "homelab")
_FRONT_PAGE = "https://app.local.example.com/"
_VAULT_ROUTER = "homelab-vault-mcp-701891c728760ffaadce@kubernetescrd"

DROPPED = {
    "health": (_APP, _probe("/health")),
    "healthz": (_APP, _probe("/healthz")),
    "api-health": (_APP, _probe("/api/health")),
    "health-jwks": (_APP, _probe("/health/jwks")),
    "kube-probe": (_APP, _kube_probe()),
    "couchdb-up": (
        ("couchdb", "homelab"),
        "[notice] 2026-12-31T00:04:23.353409Z nonode@nohost <0.1.0> 89c36deabe "
        "127.0.0.1:5984 127.0.0.1 admin GET /_up 200 ok 1",
    ),
    "mqtt-probe-connect": (
        _MQTT,
        "1798675343: New connection from 10.42.0.1:48088 on port 1883.",
    ),
    "mqtt-probe-disconnect": (
        _MQTT,
        "1798675343: Client 10.42.0.1 [10.42.0.1:48088] disconnected: connection closed "
        "by client.",
    ),
    "redis-save-reason": (_REDIS, _redis("1 changes in 60 seconds. Saving...")),
    "redis-save-start": (_REDIS, _redis("Background saving started by pid 242779")),
    "redis-save-end": (_REDIS, _redis("Background saving terminated with success")),
    "authelia-pod-probe": (_AUTHELIA, _authelia(_FRONT_PAGE)),
    "access-log-livesync-probe": (_ACCESS_LOG, _access_401("livesync-probe@file")),
    "access-log-vault-mcp-probe": (_ACCESS_LOG, _access_401(_VAULT_ROUTER)),
    "tempo-idle": (
        _TEMPO,
        _tempo("rpc error: code = NotFound desc = no jobs found"),
    ),
    "zot-absent-platform": (
        _ZOT,
        _zot_gc("skipping missing manifest blob while collecting referenced blobs"),
    ),
    "zot-writer-login": (_ZOT, _zot_login(_ZOT_WRITER)),
    "loki-no-deletion-warn": (_LOKI, _loki("warn", _NO_DELETION)),
    "loki-no-deletion-error": (
        _LOKI,
        _loki("error", f"rpc error: code = Unknown desc = {_NO_DELETION}"),
    ),
    "zot-probe-get": (_ZOT, _zot("GET", 200)),
    "zot-head": (_ZOT, _zot("HEAD", 200)),
    "zot-authenticated-get": (_ZOT, _zot("GET", 200, user="writer")),
    "access-log-fast-200": (_ACCESS_LOG, _access("GET", "/api/state")),
    "flux-reconciliation-finished": (
        _FLUX,
        _flux("Reconciliation finished in 168.879179ms, next run in 10m0s"),
    ),
    "flux-artifact-up-to-date": (
        _FLUX,
        _flux(
            "artifact up-to-date with remote revision: 'prod@sha256:b47a1f118ed9'",
            tail='"controller":"ocirepository","name":"homelab"',
        ),
    ),
    "flux-dependencies-ready": (
        _FLUX,
        _flux("All dependencies are ready, proceeding with reconciliation"),
    ),
    "flux-dependency-wait": (
        _FLUX,
        _flux("Dependencies do not meet ready condition, retrying in 30s"),
    ),
    "flux-commit-status-skip": (
        _FLUX,
        _flux(
            "event dropped for commit status providers due to missing commit metadata key",
            tail=f'"logger":"event-server",{_EVENT_OBJECT},"alerts":["flux-system/commit-status"]',
        ),
    ),
    "flux-dispatched-reconciliation-finished": (
        _FLUX,
        _event("Reconciliation finished in 160.739449ms, next run in 10m0s"),
    ),
    "flux-dispatched-dependency-wait": (
        _FLUX,
        _event("Dependencies do not meet ready condition, retrying in 30s"),
    ),
    "flux-unchanged-apply": (
        _FLUX,
        _apply(
            '"ClusterRole/soak":"unchanged","ConfigMap/flux-system/soak-60c68bc0":"unchanged"'
        ),
    ),
    "crowdsec-allowlisted-waf-skip": (_CROWDSEC, _waf_skip()),
    "crowdsec-watcher-login": (_CROWDSEC, _lapi("POST /v1/watchers/login", 200)),
    "crowdsec-usage-metrics": (_CROWDSEC, _lapi("POST /v1/usage-metrics", 201)),
}

SHIPPED = {
    "health-of-an-app-the-list-does-not-name": (
        ("some-app", "homelab"),
        _probe("/health"),
    ),
    "health-failed": (_APP, _probe("/health", 503)),
    "health-of-another-path": (_APP, _probe("/api/healthy")),
    "kube-probe-failed": (_APP, _kube_probe(status=500)),
    "a-person-on-the-front-page": (_APP, _kube_probe(agent="Mozilla/5.0")),
    "mqtt-lan-client": (
        _MQTT,
        "1798675343: New connection from 192.0.2.7:48088 on port 1883.",
    ),
    "mqtt-probe-address-timed-out": (
        _MQTT,
        "1798675343: Client bridge [10.42.0.8:48088] disconnected: exceeded timeout.",
    ),
    "redis-failed-save": (_REDIS, _redis("Background saving error", level="#")),
    "redis-start": (_REDIS, _redis("Ready to accept connections tcp")),
    "authelia-deeper-path": (_AUTHELIA, _authelia(f"{_FRONT_PAGE}settings")),
    "authelia-public-name": (_AUTHELIA, _authelia("https://app.example.com/")),
    "authelia-outside-the-cluster": (
        _AUTHELIA,
        _authelia(_FRONT_PAGE, ip="192.0.2.7"),
    ),
    "authelia-a-signed-in-user": (_AUTHELIA, _authelia(_FRONT_PAGE, who="'alice'")),
    "access-log-401-on-another-route": (
        _ACCESS_LOG,
        _access_401("homelab-sonarr-701891c728760ffaadce@kubernetescrd"),
    ),
    "access-log-401-from-outside": (
        _ACCESS_LOG,
        _access_401(_VAULT_ROUTER, ip="192.0.2.7"),
    ),
    "tempo-another-error": (_TEMPO, _tempo("context deadline exceeded")),
    "zot-another-gc-warning": (_ZOT, _zot_gc("failed to remove blob")),
    "zot-another-identitys-login": (_ZOT, _zot_login("someone-else")),
    "loki-another-error": (
        _LOKI,
        _loki("error", "rpc error: code = Unknown desc = context deadline exceeded"),
    ),
    "zot-tag-put": (_ZOT, _zot("PUT", 201, user="writer")),
    "zot-tag-delete": (_ZOT, _zot("DELETE", 202, user="writer")),
    "zot-missing-manifest": (_ZOT, _zot("GET", 404)),
    "zot-read-at-warning": (_ZOT, _zot("GET", 200, level="warn")),
    "zot-gc-pass": (
        _ZOT,
        _zot_event("gc successfully completed for /var/lib/zot/dockerhub/x", "gc"),
    ),
    "zot-sync": (_ZOT, _zot_event("successfully synced image", "sync")),
    "access-log-password-accepted": (
        _ACCESS_LOG,
        _access("POST", "/api/firstfactor"),
    ),
    "access-log-code-accepted": (
        _ACCESS_LOG,
        _access("POST", "/api/secondfactor/totp"),
    ),
    "access-log-consent-answered": (
        _ACCESS_LOG,
        _access("POST", "/api/oidc/consent"),
    ),
    "flux-apply-that-created-an-object": (
        _FLUX,
        _apply(
            '"ClusterRole/soak":"unchanged","Job/flux-system/soak-c7b48189":"created"'
        ),
    ),
    "flux-podsecurity-warning": (
        _FLUX,
        _flux(
            'would violate PodSecurity \\"baseline:latest\\": hostPort (container \\"x\\")'
        ),
    ),
    "flux-error": (
        _FLUX,
        _flux(
            "Failed to watch",
            level="error",
            tail='"error":"failed to list *v1.OCIRepository: apiserver not ready"',
        ),
    ),
    "flux-error-reconciliation-finished": (
        _FLUX,
        _flux("Reconciliation finished in 1.2s, next run in 10m0s", level="error"),
    ),
    "flux-dispatched-health-check-failure": (
        _FLUX,
        _event(
            "Health check failed after 5m0s: timeout waiting for: [Deployment/homelab/x]"
        ),
    ),
    "flux-reconciliation-line-from-another-namespace": (
        ("manager", "homelab"),
        _flux("Reconciliation finished in 168.879179ms, next run in 10m0s"),
    ),
    "crowdsec-ban": (
        _CROWDSEC,
        'time="2026-11-19T06:26:30-06:00" level=info msg="(k8s-traefik-agent/crowdsec) '
        "crowdsecurity/http-probing by ip 198.51.100.9 (US/8075) : 4h ban on Ip "
        '198.51.100.9" module=db',
    ),
    "crowdsec-waf-block": (
        _CROWDSEC,
        'time="2026-11-19T07:50:47-06:00" level=info msg="WAF block: '
        'crowdsecurity/vpatch-git-config from 198.51.100.9 (10.42.0.238)"',
    ),
    "crowdsec-warning": (
        _CROWDSEC,
        'time="2026-11-19T07:14:50-06:00" level=warning msg="sqlite is not using WAL mode, '
        'LAPI might become unresponsive when inserting the community blocklist"',
    ),
    "crowdsec-refused-login": (_CROWDSEC, _lapi("POST /v1/watchers/login", 403)),
    "crowdsec-waf-skip-at-warning": (_CROWDSEC, _waf_skip(level="warning")),
    "crowdsec-agent-sidecar-login": (
        ("crowdsec-agent", "homelab"),
        _lapi("POST /v1/watchers/login", 200),
    ),
}


@pytest.mark.parametrize(("source", "line"), DROPPED.values(), ids=DROPPED.keys())
def test_a_routine_info_line_is_dropped(source, line):
    container, namespace = source
    assert dropped_by(container, line, namespace) is not None


@pytest.mark.parametrize(("source", "line"), SHIPPED.values(), ids=SHIPPED.keys())
def test_a_change_a_warning_or_a_failure_still_ships(source, line):
    container, namespace = source
    assert dropped_by(container, line, namespace) is None


_FLUX_ACCOUNT = "system:serviceaccount:flux-system:kustomize-controller"


def _audit_patch(user: str, query: str) -> str:
    return (
        '{"kind":"Event","apiVersion":"audit.k8s.io/v1","level":"Metadata",'
        '"auditID":"57a09462-3df6-4683-a3a6-9c88d1190dfe","stage":"ResponseComplete",'
        f'"requestURI":"/api/v1/namespaces/homelab/configmaps/x?{query}","verb":"patch",'
        f'"user":{{"username":"{user}","groups":["system:authenticated"]}},'
        '"responseStatus":{"metadata":{},"code":200}}'
    )


_DRY_RUN = r"dryRun=All\u0026fieldManager=kustomize-controller\u0026force=true"
_APPLY = r"fieldManager=kustomize-controller\u0026force=true"


def test_a_dry_run_of_the_deploy_tool_is_dropped():
    line = _audit_patch(_FLUX_ACCOUNT, _DRY_RUN)
    assert dropped_by("", line, process="k8s_audit") == "flux_dry_run_audit"


@pytest.mark.parametrize(
    "line",
    [
        _audit_patch(_FLUX_ACCOUNT, _APPLY),
        _audit_patch("system:admin", _DRY_RUN),
    ],
    ids=["a-real-change-by-the-same-account", "a-dry-run-by-anyone-else"],
)
def test_every_other_audit_request_ships(line):
    assert dropped_by("", line, process="k8s_audit") is None
