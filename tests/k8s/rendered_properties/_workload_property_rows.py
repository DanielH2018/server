"""Rendered-manifest property rows whose subject is a workload, a Service or every object.

`test_rendered_properties.py` runs these rows beside its own. The rules for what makes a row are in
its docstring.
"""

from validate.validate_lib.k8s_schema import NO_SCHEMA, schema_error

from _k8s_render import pod_spec
from _property_table import Property

POD_KINDS = frozenset({"Deployment", "DaemonSet", "StatefulSet", "CronJob", "Job"})

OBSERVABILITY = "observability"


OBSERVABILITY_MACRO_SERVICES = frozenset(
    {"grafana", "kube-state-metrics", "otel-collector"}
)


def _macro_services(role: str, tpl: str, doc: dict):
    if doc.get("kind") != "Service":
        return
    name = doc["metadata"]["name"]
    if (role == OBSERVABILITY and name in OBSERVABILITY_MACRO_SERVICES) or role in {
        "nut",
        "karakeep",
    }:
        yield f"{role}/{name}", doc


def _service_namespace_offence(role: str, doc: dict) -> str | None:
    expected = OBSERVABILITY if role == OBSERVABILITY else "homelab"
    actual = doc["metadata"].get("namespace")
    if actual == expected:
        return None
    return f"Service renders into {actual!r}, not {expected!r}"


def _every_object(role: str, tpl: str, doc: dict):
    yield f"{doc.get('apiVersion')} {doc.get('kind')}", doc


def _no_schema_offence(role: str, doc: dict) -> str | None:
    if schema_error(doc) is not NO_SCHEMA:
        return None
    return (
        "no schema. Add a core group's file to CORE_GROUP_FILES in "
        "scripts/validate/refresh_vendored_schemas.py and run it, or vendor the manifest that "
        "defines the CRD with scripts/dev/vendor_manifest.py"
    )


def unwritable_paths_offence(
    doc: dict, container_name: str, paths: frozenset[str]
) -> str | None:
    """Why read-only container `container_name` of `doc` cannot write `paths`, or None."""
    spec = pod_spec(doc)
    container = next(
        (c for c in spec.get("containers", []) if c["name"] == container_name), None
    )
    if container is None:
        return f"no container named {container_name}"
    if container.get("securityContext", {}).get("readOnlyRootFilesystem") is not True:
        return "the root is not read-only, so this property no longer means anything"
    # Only an emptyDir counts: a PVC at the path satisfies a mount check while being RWO and
    # node-pinning a stateless pod.
    empty_dirs = {v["name"] for v in spec.get("volumes", []) if "emptyDir" in v}
    writable = {
        m["mountPath"]
        for m in container.get("volumeMounts", [])
        if m["name"] in empty_dirs
    }
    if missing := sorted(paths - writable):
        return f"{container_name} cannot write {missing}: no emptyDir is mounted there"
    return None


def pod_specs(role: str, tpl: str, doc: dict):
    # The object name is in the key because one template can carry two Deployments.
    if doc.get("kind") in POD_KINDS:
        yield f"{doc['kind']}/{doc['metadata']['name']}", pod_spec(doc)


def _automount_offence(role: str, pod: dict) -> str | None:
    if pod.get("serviceAccountName"):
        return None
    if pod.get("automountServiceAccountToken") is False:
        return None
    return (
        "names no serviceAccountName and does not set automountServiceAccountToken: false, "
        "so the default SA's token is mounted into a pod that never uses it"
    )


def _shared_token_offence(role: str, pod: dict) -> str | None:
    if not pod.get("serviceAccountName") or len(pod["containers"]) < 2:
        return None
    if pod.get("automountServiceAccountToken") is False:
        return None
    return (
        "automounts its ServiceAccount's token into every container. Set "
        "automountServiceAccountToken: false and project the token into the container that uses it"
    )


def _service_links_offence(role: str, pod: dict) -> str | None:
    if pod.get("enableServiceLinks") is False:
        return None
    return "inherits Docker-link env vars for every Service in the namespace"


_TOKEN_PATHS = ("/run/secrets", "/var/run/secrets")
_TOKEN_MOUNT = "/var/run/secrets/kubernetes.io/serviceaccount"
_TOKEN_FILES = frozenset({"token", "ca.crt", "namespace"})


def _projects_the_token(volume: dict) -> bool:
    """Whether `volume` holds the three files the kubelet's own token volume holds."""
    paths = set()
    for source in volume.get("projected", {}).get("sources", []):
        if token := source.get("serviceAccountToken"):
            paths.add(token["path"])
        for kind in ("configMap", "downwardAPI"):
            paths |= {item["path"] for item in source.get(kind, {}).get("items", [])}
    return paths == _TOKEN_FILES


def volume_mounts(role: str, tpl: str, doc: dict):
    """One subject per container mount, init containers included, keyed by role."""
    if doc.get("kind") not in POD_KINDS:
        return
    pod = pod_spec(doc)
    volumes = {volume["name"]: volume for volume in pod.get("volumes", [])}
    for container in pod.get("initContainers", []) + pod.get("containers", []):
        for mount in container.get("volumeMounts", []):
            yield (
                role,
                {
                    "container": container["name"],
                    "path": mount["mountPath"],
                    "volume": volumes.get(mount["name"], {}),
                },
            )


def token_path_offence(role: str, mount: dict) -> str | None:
    path = mount["path"].rstrip("/")
    if not any(path == r or path.startswith(r + "/") for r in _TOKEN_PATHS):
        return None
    if path == _TOKEN_MOUNT and _projects_the_token(mount["volume"]):
        return None
    return f"{mount['container']} mounts {path}, shadowing the ServiceAccount token"


def _mounted(path: str, volume: dict | None = None) -> dict:
    return {"container": "app", "path": path, "volume": volume or {}}


_SECRET = {"secret": {"secretName": "x"}}


def _projection(*paths: str) -> dict:
    token = {"serviceAccountToken": {"path": "token"}}
    items = [{"path": path} for path in paths if path != "token"]
    return {"projected": {"sources": [token, {"configMap": {"items": items}}]}}


# 88 pod templates render, Jobs and CronJobs included. Close enough to notice a contraction.
MIN_POD_TEMPLATES = 78
# One pod per role the census was written against, so a lost role is named, not counted.
POD_TEMPLATES_MUST_FIND = frozenset(
    {
        "Deployment/prometheus",
        "Deployment/valheim",
        "Deployment/valheim-stats",
        "DaemonSet/dri-device-plugin",
        "Deployment/traefik",
        "Deployment/authelia",
    }
)

WORKLOAD_PROPERTIES = (
    Property(
        name="sa-less-pods-refuse-the-default-token",
        reason=(
            "A pod that names no ServiceAccount runs as `default`, whose token grants nothing "
            "this cluster's RBAC hands out. A token that grants nothing is still a bearer "
            "credential on a tmpfs in every container. "
            "scripts/renderer/builders/workload.py:pod_shell encodes the rule (no service_account -> "
            "`false`; one named -> no line), so an offence on a Deployment or DaemonSet is a "
            "call that overrides it. A pod that names an SA is left alone: the SA object may set "
            "the field, and the pod's own value then means nothing. Read off the parsed pod "
            "spec, because a grep counts the `automountServiceAccountToken: true` on a "
            "ServiceAccount OBJECT as if it were the pod's."
        ),
        select=pod_specs,
        offence=_automount_offence,
        red=("nut", {}),
        green=("nut", {"automountServiceAccountToken": False}),
        more_red=(
            ("nut", {"automountServiceAccountToken": True}),
            ("nut", {"automountServiceAccountToken": "false"}),
        ),
        more_green=(
            ("observability", {"serviceAccountName": "prometheus"}),
            (
                "headlamp",
                {
                    "serviceAccountName": "headlamp",
                    "automountServiceAccountToken": True,
                },
            ),
        ),
        min_matches=MIN_POD_TEMPLATES,
        must_find=POD_TEMPLATES_MUST_FIND,
    ),
    Property(
        name="a-shared-pod-automounts-no-named-token",
        reason=(
            "An automounted token goes to every container of the pod, and a sidecar beside the "
            "container that calls the API server has no use for it. A pod with more than one "
            "long-running container projects the token into the ones that call the API, as "
            "traefik's `traefik-api-token` volume does. Init containers do not count: they end "
            "before the app starts."
        ),
        select=pod_specs,
        offence=_shared_token_offence,
        red=("traefik", {"serviceAccountName": "x", "containers": [{}, {}]}),
        green=(
            "traefik",
            {
                "serviceAccountName": "x",
                "automountServiceAccountToken": False,
                "containers": [{}, {}],
            },
        ),
        more_green=(("headlamp", {"serviceAccountName": "x", "containers": [{}]}),),
        min_matches=MIN_POD_TEMPLATES,
        must_find=POD_TEMPLATES_MUST_FIND,
    ),
    Property(
        name="pods-disable-service-link-env-vars",
        reason=(
            "Kubernetes injects <NAME>_SERVICE_HOST, <NAME>_PORT_<n>_TCP and so on for every "
            "Service in the namespace, and an app that reads its config from <NAME>_* env vars "
            "takes them as configuration. Authelia did, and exited before serving anything: "
            "`error occurred performing deprecation mapping for keys 'server.host', "
            "'server.port', and 'server.path' to new key server.address: the new key already "
            "exists with value 'tcp4://:9091' but the deprecated keys and the new key can't "
            "both be configured`. A Service name matching an app's env-var prefix is the normal "
            "case in this namespace, so every pod template of every kind sets "
            "enableServiceLinks: false, not just `deployment.yaml.j2`."
        ),
        select=pod_specs,
        offence=_service_links_offence,
        red=("authelia", {}),
        green=("authelia", {"enableServiceLinks": False}),
        more_red=(
            ("authelia", {"enableServiceLinks": True}),
            ("authelia", {"enableServiceLinks": "false"}),
        ),
        min_matches=MIN_POD_TEMPLATES,
        must_find=POD_TEMPLATES_MUST_FIND,
    ),
    Property(
        name="service-macro-places-the-namespace",
        reason=(
            "observability's grafana, kube-state-metrics and otel-collector Services were "
            "hand-written only because the `service()` macro hard-coded `k8s_namespace` "
            "(#3355). They now call it with `namespace=k8s_observability_namespace`, and nut "
            "and karakeep pass no namespace, so they keep `homelab`. A Service in the wrong "
            "namespace parses, schema-checks and applies cleanly beside a Deployment it can "
            "never select, so the manifest validator cannot see a dropped argument."
        ),
        select=_macro_services,
        offence=_service_namespace_offence,
        red=(OBSERVABILITY, {"metadata": {"namespace": "homelab"}}),
        green=("nut", {"metadata": {"namespace": "homelab"}}),
        must_find=frozenset(
            {f"{OBSERVABILITY}/{name}" for name in OBSERVABILITY_MACRO_SERVICES}
            | {"nut/nut"}
        ),
    ),
    Property(
        name="rendered-kinds-have-vendored-schemas",
        reason=(
            "validate/render_lib/k8s.py reports an object with no schema as skipped and lets it "
            "through, so a manifest in a new API group, or a new CRD kind, would arrive checked "
            "by nothing."
        ),
        select=_every_object,
        offence=_no_schema_offence,
        red=(
            "nut",
            {
                "apiVersion": "autoscaling/v2",
                "kind": "HorizontalPodAutoscaler",
                "metadata": {"name": "x"},
            },
        ),
        green=(
            "nut",
            {"apiVersion": "v1", "kind": "Service", "metadata": {"name": "x"}},
        ),
        # One kind per vendored core group the tree uses, plus each CRD.
        must_find=frozenset(
            {
                "v1 Service",
                "apps/v1 Deployment",
                "batch/v1 CronJob",
                "discovery.k8s.io/v1 EndpointSlice",
                "networking.k8s.io/v1 NetworkPolicy",
                "rbac.authorization.k8s.io/v1 Role",
                "storage.k8s.io/v1 StorageClass",
                "traefik.io/v1alpha1 IngressRoute",
            }
        ),
    ),
    Property(
        name="no-mount-shadows-the-serviceaccount-token",
        reason=(
            "`/run/secrets` is the Docker convention for file-mounted credentials and does not "
            "survive the port. `/var/run/secrets` symlinks to it, and Kubernetes projects the "
            "ServiceAccount token there, so a read-only volume at either path leaves runc unable "
            "to create the mountpoint (`mkdirat .../rootfs/run/secrets/kubernetes.io: read-only "
            "file system`). The pod CrashLoops with a message that says nothing about the mount. "
            "Every pod kind and init container is read as it renders, so a path built from a "
            "variable is checked at its value. One mount passes: at the token's exact path, a "
            "projected volume that holds the token, the CA and the namespace, which is what the "
            "kubelet would mount there."
        ),
        select=volume_mounts,
        offence=token_path_offence,
        red=("karakeep", _mounted("/var/run/secrets/x/")),
        green=("karakeep", _mounted("/run/secretsx")),
        more_red=(
            ("karakeep", _mounted("/run/secrets")),
            ("traefik", _mounted(_TOKEN_MOUNT, _SECRET)),
            ("traefik", _mounted("/var/run/secrets", _projection(*_TOKEN_FILES))),
            ("traefik", _mounted(_TOKEN_MOUNT, _projection("token", "ca.crt"))),
        ),
        more_green=(("traefik", _mounted(_TOKEN_MOUNT, _projection(*_TOKEN_FILES))),),
        # 258 mounts render across 52 roles. Close enough to notice a contraction.
        min_matches=230,
        must_find=frozenset({"karakeep", "headlamp"}),
    ),
)
