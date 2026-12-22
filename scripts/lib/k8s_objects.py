"""The typed view of any Kubernetes object that several readers share.

A YAML reader parses first: `renderer/renderer_lib/documents.py:parse_documents` does it for a
rendered manifest. `lib/longhorn_lib/longhorn_objects.py` builds the Longhorn records on this one.

A reader that runs `kubectl get ... -o json` builds a `K8sObject` right after parsing the body,
then passes it on. The record owns the field names and the defaults for a missing field. No
caller indexes `.metadata`, `.spec`, `.status` or `.status.conditions` itself.

The module imports the stdlib and `lib.k8s_conditions` alone, because it ships beside the
scripts that read it: the host packages install both under a `lib/` beside `k3s_gates.py` and
the backup-health reader.

Typical usage example:

    nodes = [K8sObject.from_item(item) for item in items]
    ready = {n.name for n in nodes if n.condition("Ready") is ConditionStatus.TRUE}
"""

from collections.abc import Mapping
from dataclasses import dataclass

from lib.k8s_conditions import (
    NO_CONDITION,
    Condition,
    ConditionStatus,
    parse_conditions,
)


@dataclass(frozen=True)
class K8sObject:
    """The fields every Kubernetes object carries, read once.

    Attributes:
        kind: `.kind`; "" when a single-object read omits it.
        name: `.metadata.name`.
        namespace: `.metadata.namespace`; "" for a cluster-scoped object.
        generation: `.metadata.generation`, or None when it is no int.
        labels: `.metadata.labels`.
        annotations: `.metadata.annotations`.
        spec: `.spec`, unparsed, for the fields only one kind has.
        status: `.status`, unparsed, for the fields only one kind has.
        conditions: `.status.conditions`, as `parse_conditions` reads them.
    """

    kind: str
    name: str
    namespace: str
    generation: int | None
    labels: Mapping[str, str]
    annotations: Mapping[str, str]
    spec: Mapping
    status: Mapping
    conditions: dict[str, Condition]

    def condition(self, kind: str) -> ConditionStatus:
        """The `status` of condition `kind`; `UNKNOWN` when it has none."""
        return self.conditions.get(kind, NO_CONDITION).status

    @classmethod
    def from_item(cls, item: Mapping) -> K8sObject:
        """One parsed object, such as an entry of a list's `.items`.

        A missing field never raises: a missing string is "" and a missing map is empty.
        """
        meta = item.get("metadata") or {}
        generation = meta.get("generation")
        return cls(
            kind=str(item.get("kind") or ""),
            name=str(meta.get("name") or ""),
            namespace=str(meta.get("namespace") or ""),
            generation=generation if isinstance(generation, int) else None,
            labels=meta.get("labels") or {},
            annotations=meta.get("annotations") or {},
            spec=item.get("spec") or {},
            status=item.get("status") or {},
            conditions=parse_conditions(item),
        )
