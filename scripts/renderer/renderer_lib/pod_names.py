"""The pod template of a rendered document, and the ConfigMaps and Secrets it names."""

from collections.abc import Mapping

from lib.k8s_objects import K8sObject

# The kinds `kubectl rollout restart` acts on.
WORKLOAD_KINDS = frozenset({"Deployment", "DaemonSet", "StatefulSet"})

Ref = tuple[str, str]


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


def pod_references(template: Mapping) -> set[Ref]:
    """Each `(kind, name)` of a ConfigMap or Secret that `template` names.

    It reads `envFrom` and `env[].valueFrom` of every container and init container, and
    every volume, a projected volume's sources included.
    """
    spec = template.get("spec") or {}
    found: set[Ref] = set()
    for container in [
        *(spec.get("containers") or []),
        *(spec.get("initContainers") or []),
    ]:
        for source in container.get("envFrom") or []:
            if (source.get("configMapRef") or {}).get("name"):
                found.add(("ConfigMap", source["configMapRef"]["name"]))
            if (source.get("secretRef") or {}).get("name"):
                found.add(("Secret", source["secretRef"]["name"]))
        for env in container.get("env") or []:
            value_from = env.get("valueFrom") or {}
            if (value_from.get("configMapKeyRef") or {}).get("name"):
                found.add(("ConfigMap", value_from["configMapKeyRef"]["name"]))
            if (value_from.get("secretKeyRef") or {}).get("name"):
                found.add(("Secret", value_from["secretKeyRef"]["name"]))
    for volume in spec.get("volumes") or []:
        sources = [volume] + [
            s for s in (volume.get("projected") or {}).get("sources") or []
        ]
        for source in sources:
            if (source.get("configMap") or {}).get("name"):
                found.add(("ConfigMap", source["configMap"]["name"]))
            if (source.get("secret") or {}).get("secretName"):
                found.add(("Secret", source["secret"]["secretName"]))
            if (source.get("secret") or {}).get("name"):
                found.add(("Secret", source["secret"]["name"]))
    return found
