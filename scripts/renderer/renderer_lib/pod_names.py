"""The pod template of a rendered document, and the ConfigMaps and Secrets it names."""

from collections.abc import Iterator, Mapping

from lib.k8s_objects import K8sObject

# The kinds `kubectl rollout restart` acts on.
WORKLOAD_KINDS = frozenset({"Deployment", "DaemonSet", "StatefulSet"})

Ref = tuple[str, str]

# Each field that names a ConfigMap or Secret, its kind, and the key that holds the name.
_REF_FIELDS = (
    ("configMapRef", "ConfigMap", "name"),
    ("configMapKeyRef", "ConfigMap", "name"),
    ("configMap", "ConfigMap", "name"),
    ("secretRef", "Secret", "name"),
    ("secretKeyRef", "Secret", "name"),
    ("secret", "Secret", "secretName"),
    ("secret", "Secret", "name"),
)


def pod_template(obj: K8sObject) -> dict | None:
    """The pod template of a workload document, or None for any other document."""
    if obj.kind not in WORKLOAD_KINDS:
        return None
    template = obj.spec.get("template")
    return template if isinstance(template, dict) else None


def any_pod_template(obj: K8sObject) -> dict | None:
    """The pod template of any document that runs a pod: a workload, a Job or a CronJob."""
    if obj.kind == "CronJob":
        job = (obj.spec.get("jobTemplate") or {}).get("spec") or {}
        template = job.get("template")
    elif obj.kind == "Job":
        template = obj.spec.get("template")
    else:
        return pod_template(obj)
    return template if isinstance(template, dict) else None


def _named(source: Mapping) -> Iterator[Ref]:
    """Each object that one `envFrom` entry, `valueFrom`, volume or projected source names."""
    for field, kind, name_key in _REF_FIELDS:
        if name := (source.get(field) or {}).get(name_key):
            yield kind, name


def pod_references(template: Mapping) -> set[Ref]:
    """Each `(kind, name)` of a ConfigMap or Secret that `template` names.

    It reads `envFrom` and `env[].valueFrom` of every container and init container, and
    every volume, a projected volume's sources included.
    """
    spec = template.get("spec") or {}
    sources: list[Mapping] = []
    for container in [
        *(spec.get("containers") or []),
        *(spec.get("initContainers") or []),
    ]:
        sources += container.get("envFrom") or []
        sources += [env.get("valueFrom") or {} for env in container.get("env") or []]
    for volume in spec.get("volumes") or []:
        sources += [volume, *((volume.get("projected") or {}).get("sources") or [])]
    return {ref for source in sources for ref in _named(source)}
