"""Rendered-manifest property rows over a pod's kernel confinement and the admission policies.

`test_rendered_properties.py` runs these rows beside its own; the rules for what makes a row are
in its docstring.
"""

import ast
from functools import cache

from _k8s_render import rendered_docs
from _property_table import Property
from lib import yaml_fast
from lib.git import tracked_matching
from lib.json_types import as_object
from lib.repo_paths import REPO
from renderer.renderer_lib.digest_job import NOBODY
from _workload_property_rows import (
    MIN_POD_TEMPLATES,
    POD_TEMPLATES_MUST_FIND,
    pod_specs,
)


def _unconfined_seccomp_offence(role: str, pod: dict) -> str | None:
    levels = [("the pod", pod.get("securityContext") or {})]
    for key in ("initContainers", "containers", "ephemeralContainers"):
        for container in pod.get(key) or []:
            levels.append(
                (
                    f"container {container.get('name')!r}",
                    container.get("securityContext") or {},
                )
            )
    unconfined = [
        where
        for where, context in levels
        if (context.get("seccompProfile") or {}).get("type") == "Unconfined"
    ]
    if not unconfined:
        return None
    return (
        f"{', '.join(unconfined)} sets seccompProfile Unconfined, which opts out of the "
        "kubelet's seccomp-default. Drop it, or add an `allow` entry giving the reason"
    )


def _seccomp(profile_type: str) -> dict:
    return {"seccompProfile": {"type": profile_type}}


@cache
def _rendered_policy_names() -> frozenset[str]:
    return frozenset(
        doc["metadata"]["name"]
        for _role, _tpl, doc in rendered_docs()
        if doc["kind"] == "ValidatingAdmissionPolicy"
    )


def _policy_bindings(role: str, tpl: str, doc: dict):
    if doc["kind"] == "ValidatingAdmissionPolicyBinding":
        yield doc["metadata"]["name"], doc


def _unrendered_policy_offence(role: str, binding: dict) -> str | None:
    policy = binding["spec"]["policyName"]
    if policy in _rendered_policy_names():
        return None
    return (
        f"binds policy {policy!r}, and no rendered ValidatingAdmissionPolicy has that name; "
        "a policy created later under it would be enforced at once"
    )


def _validating_policies(role: str, tpl: str, doc: dict):
    if doc["kind"] == "ValidatingAdmissionPolicy":
        yield doc["metadata"]["name"], doc


@cache
def _strings_in_admission_tests() -> frozenset[str]:
    """Every string literal of each test module that imports the CEL evaluator."""
    texts = [p.read_text() for p in tracked_matching(REPO, "tests/**/test_*.py")]
    return frozenset(
        node.value
        for text in texts
        if "from _admission_cel import" in text
        for node in ast.walk(ast.parse(text))
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    )


def _unevaluated_policy_offence(role: str, policy: dict) -> str | None:
    if policy["metadata"]["name"] in _strings_in_admission_tests():
        return None
    return (
        "no test that imports tests/_admission_cel.py names this policy, so nothing "
        "evaluates its CEL before the API server does"
    )


_LONGHORN_MANAGER_PORT = 9500


def _longhorn_manager_policies(role: str, tpl: str, doc: dict):
    if role == "longhorn" and doc["kind"] == "NetworkPolicy":
        selector = doc["spec"]["podSelector"].get("matchLabels") or {}
        if selector.get("app") == "longhorn-manager":
            yield doc["metadata"]["name"], doc


def _manager_api_peer_offence(role: str, policy: dict) -> str | None:
    for rule in policy["spec"].get("ingress") or []:
        ports = {p.get("port") for p in rule.get("ports") or []}
        if _LONGHORN_MANAGER_PORT not in ports:
            continue
        for peer in rule.get("from") or []:
            if not (peer.get("podSelector") or {}).get("matchLabels"):
                return (
                    f"admits {peer} to {_LONGHORN_MANAGER_PORT}, the manager's "
                    "unauthenticated API, with no pod label; name the scraping pod"
                )
    return None


def _manager_policy(peer: dict) -> dict:
    return {
        "spec": {
            "ingress": [{"from": [peer], "ports": [{"port": _LONGHORN_MANAGER_PORT}]}]
        }
    }


_OBSERVABILITY = {
    "namespaceSelector": {
        "matchLabels": {"kubernetes.io/metadata.name": "observability"}
    }
}


def _lapi_config(role: str, tpl: str, doc: dict):
    if role == "crowdsec" and doc["kind"] == "Secret":
        if doc["metadata"]["name"] == "crowdsec-config":
            yield "crowdsec-config", doc


def _remote_registration_offence(role: str, secret: dict) -> str | None:
    text = (secret.get("stringData") or {}).get("config.yaml.local")
    if text is not None:
        local = as_object(yaml_fast.safe_load(text), "config.yaml.local")
        api = as_object(local.get("api", {}), "config.yaml.local api")
        server = as_object(api.get("server", {}), "config.yaml.local api.server")
        if server.get("disable_remote_lapi_registration") is True:
            return None
    return (
        "config.yaml.local does not set api.server.disable_remote_lapi_registration: true, so "
        "any caller that reaches the LAPI can POST /v1/watchers and create a pending machine"
    )


def _lapi_secret(local: str | None) -> dict:
    data = {} if local is None else {"config.yaml.local": local}
    return {"stringData": data}


def _binding(policy: str) -> dict:
    return {
        "kind": "ValidatingAdmissionPolicyBinding",
        "metadata": {"name": "fake-binding"},
        "spec": {"policyName": policy, "validationActions": ["Deny"]},
    }


def _unstated_root_filesystem_offence(role: str, pod: dict) -> str | None:
    unstated = [
        container.get("name")
        for key in ("initContainers", "containers")
        for container in pod.get(key) or []
        if not isinstance(
            (container.get("securityContext") or {}).get("readOnlyRootFilesystem"), bool
        )
    ]
    if not unstated:
        return None
    return (
        f"containers {unstated} do not set readOnlyRootFilesystem. Write "
        "`readOnlyRootFilesystem: true`, with an emptyDir for each path the container "
        "writes, or `workload.root_filesystem(writable_root=<reason>)`"
    )


def _containers(*contexts: dict) -> dict:
    return {
        "containers": [
            {"name": f"c{i}", "securityContext": context}
            for i, context in enumerate(contexts)
        ]
    }


_WIREGUARD_RUNS_AS_ROOT = (
    "every service in the sidecar runs as root, so s6 signals each without KILL"
)


def _added_capabilities(container: dict) -> list[str]:
    context = container.get("securityContext") or {}
    return (context.get("capabilities") or {}).get("add") or []


def _user_switching_containers(role: str, tpl: str, doc: dict):
    """The containers that may switch user, native sidecars included."""
    for _name, pod in pod_specs(role, tpl, doc):
        for key in ("initContainers", "containers"):
            for container in pod.get(key) or []:
                if "SETUID" in _added_capabilities(container):
                    yield f"{role}/{container['name']}", container


def _cannot_signal_offence(role: str, container: dict) -> str | None:
    if "KILL" in _added_capabilities(container):
        return None
    return (
        "adds SETUID without KILL, so its root process cannot stop an app it runs as another "
        "user. Add KILL, or add an `allow` entry giving the reason"
    )


def _with_capabilities(*add: str) -> dict:
    return {"securityContext": {"capabilities": {"add": list(add), "drop": ["ALL"]}}}


def _sees_host_processes(pod: dict) -> bool:
    return bool(pod.get("hostPID")) or any(
        volume["hostPath"]["path"].rstrip("/") in ("", "/proc")
        for volume in pod.get("volumes") or []
        if "hostPath" in volume
    )


def _host_view_pods(role: str, tpl: str, doc: dict):
    for name, pod in pod_specs(role, tpl, doc):
        if _sees_host_processes(pod):
            yield name, {"workload": f"{role}/{name}", "pod": pod}


def _container_uids(pod: dict) -> list[int | None]:
    """Each container's uid: its `runAsUser`, else the pod's, else its PUID, else None."""
    pod_uid = (pod.get("securityContext") or {}).get("runAsUser")
    uids = []
    for key in ("initContainers", "containers"):
        for container in pod.get(key) or []:
            uid = (container.get("securityContext") or {}).get("runAsUser", pod_uid)
            if uid is None:
                env = container.get("env") or []
                puid = [e["value"] for e in env if e["name"] == "PUID"]
                uid = int(puid[0]) if puid else None
            uids.append(uid)
    return uids


@cache
def _rendered_uids() -> tuple[tuple[str, int], ...]:
    return tuple(
        (f"{role}/{name}", uid)
        for role, tpl, doc in rendered_docs()
        for name, pod in pod_specs(role, tpl, doc)
        for uid in _container_uids(pod)
        if uid is not None
    )


def _shared_uid_offence(role: str, subject: dict) -> str | None:
    uids = _container_uids(subject["pod"])
    if None in uids:
        return "a container states no runAsUser, so its uid is the image's"
    # The digest Jobs' default, which no rendered manifest carries.
    taken = {NOBODY["runAsUser"]} | {
        uid for other, uid in _rendered_uids() if other != subject["workload"]
    }
    if shared := sorted(taken.intersection(uids)):
        return (
            f"runs as uid {shared}, which another workload runs as too. Give it a uid "
            "and gid of its own"
        )
    return None


def _host_view_subject(*uids: int | None) -> dict:
    contexts = ({} if uid is None else {"runAsUser": uid} for uid in uids)
    return {
        "workload": "node-exporter/DaemonSet/node-exporter",
        "pod": {"hostPID": True, **_containers(*contexts)},
    }


SECURITY_PROPERTIES = (
    Property(
        name="host-view-pods-run-as-their-own-uid",
        reason=(
            "A pod with `hostPID`, or a hostPath of `/proc` or `/`, has a view of the host's "
            "processes. It runs under a uid no other rendered workload uses, and not the "
            "digest Jobs' default. A uid an image declares for itself does not render, so "
            "the row cannot compare it."
        ),
        select=_host_view_pods,
        offence=_shared_uid_offence,
        red=("node-exporter", _host_view_subject(NOBODY["runAsUser"])),
        more_red=(
            ("node-exporter", _host_view_subject(1000)),
            ("node-exporter", _host_view_subject(19100, None)),
        ),
        green=("node-exporter", _host_view_subject(19100, 19100)),
        must_find=frozenset({"DaemonSet/node-exporter"}),
    ),
    Property(
        name="root-can-signal-the-user-it-drops-to",
        reason=(
            "Many images run an init as root and the app as another user. Root needs KILL to "
            "signal another user, so without it the stop signal never reaches the app: the pod "
            "runs out its whole grace, or the init exits early, and the app is killed with its "
            "database open."
        ),
        select=_user_switching_containers,
        offence=_cannot_signal_offence,
        red=("sonarr", _with_capabilities("CHOWN", "SETUID", "SETGID")),
        green=("sonarr", _with_capabilities("CHOWN", "SETUID", "SETGID", "KILL")),
        must_find=frozenset(
            {
                "code-server/code-server",
                "freshrss/freshrss",
                "home-assistant/home-assistant",
                "jellyfin/jellyfin",
                "lidarr/lidarr",
                "livesync/couchdb",
                "pihole/pihole",
                "prowlarr/prowlarr",
                "qbittorrent/qbittorrent",
                "radarr/radarr",
                "sonarr/sonarr",
                "speedtest/speedtest",
            }
        ),
        allow={
            "freshrss/nginx": (
                "the nginx master stops its workers over a socket, and they exit 0 without KILL"
            ),
            "pihole/unbound": (
                "unbound is PID 1 and drops its own uid, so it gets the signal itself"
            ),
            "homepage/homepage": (
                "the entrypoint execs su-exec, so the app is PID 1 and gets the signal itself"
            ),
            "qbittorrent/wireguard": _WIREGUARD_RUNS_AS_ROOT,
            "slskd/wireguard": _WIREGUARD_RUNS_AS_ROOT,
        },
    ),
    Property(
        name="every-container-states-its-root-filesystem",
        reason=(
            "A container runs with a writable root unless its securityContext says "
            "`readOnlyRootFilesystem: true`. `workload.hardened_security_context` and "
            "`workload.root_filesystem` always write the key, and they write `false` only beside "
            "a `writable_root` reason at the call site. A container that omits the key was "
            "built by hand and runs writable with no stated reason, which the "
            "`writable_root` call-site census cannot see. The census row "
            "`writable-root-states-its-reason` refuses a literal `false`."
        ),
        select=pod_specs,
        offence=_unstated_root_filesystem_offence,
        red=("nut", _containers({"privileged": True})),
        green=(
            "nut",
            _containers(
                {"readOnlyRootFilesystem": True},
                {"privileged": True, "readOnlyRootFilesystem": False},
            ),
        ),
        more_red=(
            ("nut", {"initContainers": [{"name": "seed"}], "containers": []}),
            ("nut", _containers({"readOnlyRootFilesystem": "true"})),
        ),
        min_matches=MIN_POD_TEMPLATES,
        must_find=POD_TEMPLATES_MUST_FIND,
    ),
    Property(
        name="no-pod-runs-seccomp-unconfined",
        reason=(
            "Each k3s node's kubelet runs with `seccomp-default=true` (CIS 1.12 check 4.2.14), "
            "so a container whose pod names no profile gets the container runtime's default "
            "seccomp filter. An explicit `seccompProfile: {type: Unconfined}`, at pod or "
            "container level, is the one way back out, and it lifts the filter for that "
            "container without any other sign in the manifest. Each one therefore needs an "
            "`allow` entry that gives its reason. The list is empty."
        ),
        select=pod_specs,
        offence=_unconfined_seccomp_offence,
        red=("nut", {"securityContext": _seccomp("Unconfined")}),
        green=("nut", {"containers": [{"name": "nut"}]}),
        more_red=(
            (
                "nut",
                {
                    "containers": [
                        {"name": "nut", "securityContext": _seccomp("Unconfined")}
                    ]
                },
            ),
            (
                "nut",
                {
                    "initContainers": [
                        {"name": "init", "securityContext": _seccomp("Unconfined")}
                    ],
                    "containers": [{"name": "nut"}],
                },
            ),
        ),
        more_green=(
            (
                "nut",
                {
                    "securityContext": _seccomp("RuntimeDefault"),
                    "containers": [
                        {"name": "nut", "securityContext": _seccomp("Localhost")}
                    ],
                },
            ),
        ),
        min_matches=MIN_POD_TEMPLATES,
        must_find=POD_TEMPLATES_MUST_FIND,
    ),
    Property(
        name="every-admission-binding-names-a-rendered-policy",
        reason=(
            "A ValidatingAdmissionPolicyBinding whose `policyName` names no live policy "
            "enforces nothing, and no apply reports it. A policy created later under that "
            "name is enforced at once. Bindings reach the cluster only from this render, "
            "through Flux, so each binding must name a ValidatingAdmissionPolicy the same "
            "render contains."
        ),
        select=_policy_bindings,
        offence=_unrendered_policy_offence,
        red=("cluster-base", _binding("fake-missing-policy")),
        green=("longhorn-restore-drill", _binding("longhorn-restore-drill")),
        min_matches=2,
        must_find=frozenset({"longhorn-restore-drill"}),
    ),
    Property(
        name="every-admission-policy-is-evaluated-by-a-test",
        reason=(
            "A comparison with a value of the wrong type passes the create of a "
            "ValidatingAdmissionPolicy, and the policy then refuses real requests or admits "
            "the ones it is there to refuse. Running the CEL over requests that must pass and "
            "requests that must not is what finds it."
        ),
        select=_validating_policies,
        offence=_unevaluated_policy_offence,
        red=("cluster-base", {"metadata": {"name": "fake-untested-policy"}}),
        green=("longhorn", {"metadata": {"name": "longhorn-images"}}),
        min_matches=4,
        must_find=frozenset(
            {"airflow-task-pods", "longhorn-images", "longhorn-restore-drill"}
        ),
    ),
    Property(
        name="longhorn-manager-api-admits-named-pods-only",
        reason=(
            "longhorn-manager serves /metrics and its REST API on the same port, and the API "
            "has no login: a caller can delete every volume and every backup. A policy that "
            "admits that port must name the caller's pod, not a whole namespace, or every pod "
            "in it holds the API."
        ),
        select=_longhorn_manager_policies,
        offence=_manager_api_peer_offence,
        red=("longhorn", _manager_policy(_OBSERVABILITY)),
        more_red=(("longhorn", _manager_policy({"podSelector": {}})),),
        green=(
            "longhorn",
            _manager_policy(
                {
                    **_OBSERVABILITY,
                    "podSelector": {"matchLabels": {"app": "prometheus"}},
                }
            ),
        ),
        must_find=frozenset({"longhorn-manager-allow-metrics-scrape"}),
    ),
    Property(
        name="crowdsec-lapi-refuses-remote-registration",
        reason=(
            "Every CrowdSec machine is added inside the LAPI pod, by lapi-register or the "
            "entrypoint's `cscli machines add`, and agents only log in. With remote "
            "registration on, any pod or LAN client that reaches the LAPI can create pending "
            "machines through POST /v1/watchers."
        ),
        select=_lapi_config,
        offence=_remote_registration_offence,
        red=("crowdsec", _lapi_secret(None)),
        more_red=(
            (
                "crowdsec",
                _lapi_secret(
                    "api:\n  server:\n    disable_remote_lapi_registration: false\n"
                ),
            ),
        ),
        green=(
            "crowdsec",
            _lapi_secret(
                "api:\n  server:\n    disable_remote_lapi_registration: true\n"
            ),
        ),
        must_find=frozenset({"crowdsec-config"}),
    ),
)
