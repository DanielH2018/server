"""`checksum/restart`: the pod annotation that rolls a flux-owned workload (target slice D3.3c).

The renderer stamps `checksum/restart` on the pod template of every Deployment, DaemonSet and
StatefulSet of a flux-owned tag that reads a ConfigMap or Secret, and the pod rolls when the
value moves. A role's builder opts a workload out by naming it in `NO_RESTART`, with the
reason a change to its config must not roll it (`opted_out`).

A workload's value is one SHA-256 over:

- each ConfigMap and Secret its pod template names through `envFrom`, `env[].valueFrom` or
  `volumes`, from the tag's own placeholder-form render, re-serialised in canonical form, so a
  YAML comment edit moves nothing. A pod reads only its own namespace, so a same-named object
  in another namespace is no input;
- the `.source` digest of every secret key those ConfigMaps and Secrets reference as
  `${key}`, because the placeholder text does not move when the key rotates;
- for a Secret shipped as a SOPS manifest, the `.source` digest of its key, never its
  ciphertext;
- for a Secret another role renders, the `.source` digest of each key the builder's
  `OUTSIDE_SECRETS` lists for it (`outside_secrets`). pihole-exporter
  reads `pihole_password` from the pihole role's `pihole-env` this way.

A ConfigMap whose name matches `RELOADED_IN_PLACE` is never an input: its reader re-reads
the mount by itself, so an edit to it rolls nothing.

A workload that names no ConfigMap or Secret of its own render gets no annotation. `stamp` finds
a workload by name alone, so a name that two workloads of one render share is refused. Both render
modes hash the placeholder-form documents, never a stub, so a stub render and a placeholder
render of one tag carry the same value. `stamp` inserts the annotation as text, at the place
the YAML parser marks, so no other byte of the file moves: a re-serialised document would drop
the quotes around a `"${key}"` and change the type Flux substitutes into it.

`pod_references` is also what the outside-role reference test reads, so the checksum and that
test agree on what a pod names.
docs/deploy/flux-deploy-plane.md, *Restart triggers: `checksum/restart`*, is the operator's view.
"""

import fnmatch
import hashlib
import json
from collections.abc import Collection, Iterable, Mapping
from pathlib import Path

import yaml

from lib.k8s_objects import K8sObject
from renderer.renderer_lib.documents import parse_documents
from lib.repo_paths import K8S_ROLES, builder_constant
from renderer.renderer_lib.environment import RenderError
from renderer.renderer_lib.placeholders import Sentinels, references
from secrets_mgmt.cluster_vars_check import parse_source

RESTART_ANNOTATION = "checksum/restart"
# The kinds `kubectl rollout restart` acts on.
WORKLOAD_KINDS = frozenset({"Deployment", "DaemonSet", "StatefulSet"})
# DECIDED: these ConfigMaps never move `checksum/restart`. Their reader re-reads the mount by
# itself, and a roll of either reader costs an outage, because both are `Recreate`. Grafana's file
# provisioner re-reads each `grafana-dashboards-<folder>` every `updateIntervalSeconds` (30).
# Prometheus reloads `prometheus-rules` under `--config.auto-reload` (the `DECIDED: rules reload
# in place` marker in observability's builder). `pod_references` still reports them, for the outside-role reference test.
RELOADED_IN_PLACE = ("grafana-dashboards-*", "prometheus-rules")

Ref = tuple[str, str]


def opted_out(tag: str, roles: Path = K8S_ROLES) -> dict[str, str]:
    """Each workload `tag`'s builder keeps out of the restart, mapped to the reason.

    Raises:
        RenderError: `NO_RESTART` is no literal mapping, or an entry gives no reason.
    """
    found = _constant(tag, "NO_RESTART", roles)
    for name, reason in found.items():
        if not isinstance(reason, str) or not reason.strip():
            raise RenderError(
                f"{tag}: NO_RESTART names {name} with no reason a change to its config or "
                "Secret must not roll it"
            )
    return found


def outside_secrets(tag: str, roles: Path = K8S_ROLES) -> dict[str, list[str]]:
    """Each Secret another role renders that `tag`'s pods read, mapped to the keys it holds.

    The keys are `secrets/secrets.yml` key names.

    Raises:
        RenderError: `OUTSIDE_SECRETS` is no literal mapping, or an entry is not a non-empty
            list of names.
    """
    found = _constant(tag, "OUTSIDE_SECRETS", roles)
    for name, keys in found.items():
        if (
            not keys
            or not isinstance(keys, list)
            or not all(isinstance(k, str) for k in keys)
        ):
            raise RenderError(f"{tag}: OUTSIDE_SECRETS {name} lists no keys")
    return found


def _constant(tag: str, name: str, roles: Path) -> dict:
    none: dict = {}
    try:
        return builder_constant(roles / tag, name, none)
    except ValueError as exc:
        raise RenderError(str(exc)) from exc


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


def sops_secrets(sops: Mapping[str, str | None], keys: Iterable[str]) -> dict[str, set]:
    """Each Secret name a `render_sops_manifests` entry renders, mapped to its keys.

    Args:
        sops: Each entry's sentinel render, as `PlaceholderRender.sops_manifests` holds it.
        keys: The key names of `secrets/secrets.yml`.
    """
    sentinels = Sentinels(keys)
    found: dict[str, set] = {}
    for entry, text in sops.items():
        for obj, _ in parse_documents([text or ""]):
            if obj.kind == "Secret" and obj.name:
                found.setdefault(obj.name, set()).update(
                    sentinels.key_set({entry: text or ""})
                )
    return found


def restart_values(
    tag: str,
    directories: Mapping[str, Mapping[str, str]],
    keys: Iterable[str],
    source: Mapping[str, str],
    sops: Mapping[str, str | None] | None = None,
    outside: Mapping[str, Iterable[str]] | None = None,
    quiet: Collection[str] = (),
) -> dict[str, str]:
    """Each workload of `tag` that names a ConfigMap or Secret it restarts on, mapped to its value.

    Args:
        tag: The deploy tag, named in a refusal.
        directories: The tag's placeholder-form directories, each file name to its text.
        keys: The key names of `secrets/secrets.yml`.
        source: Each key in `secrets/cluster-vars.source` mapped to its digest.
        sops: The tag's `render_sops_manifests` entries mapped to their sentinel renders.
        outside: Each Secret another role renders mapped to its keys, as `outside_secrets`
            returns them.
        quiet: The workloads that take no value, as `opted_out` returns them.

    Raises:
        RenderError: Two workloads share a name, `quiet` names no rendered workload, a
            ConfigMap or Secret a workload names references a key that `.source` does not
            record, so a rotation of it would roll nothing, or no workload reads an
            `outside` Secret.
    """
    keys = frozenset(keys)
    texts = [text for files in directories.values() for text in files.values()]
    docs = parse_documents(texts)
    own = {(obj.kind, obj.namespace, obj.name): doc for obj, doc in docs}
    shipped = sops_secrets(sops or {}, keys)
    workloads: dict[str, list[tuple[str, dict]]] = {}
    for obj, _ in docs:
        if (template := pod_template(obj)) is not None:
            workloads.setdefault(obj.name, []).append((obj.namespace, template))
    outside = outside or {}
    unread = set(outside)
    values = {}
    if unknown := sorted(set(quiet) - set(workloads)):
        raise RenderError(
            f"{tag}: NO_RESTART names {unknown}, which is no Deployment, DaemonSet or "
            "StatefulSet in its render"
        )
    for name in sorted(workloads):
        if len(workloads[name]) > 1:
            raise RenderError(
                f"{tag}: {name} names {len(workloads[name])} workloads, "
                f"and {RESTART_ANNOTATION} carries one value per name"
            )
        if name in quiet:
            continue
        [(namespace, template)] = workloads[name]
        inputs = []
        for kind, ref in sorted(pod_references(template)):
            if reloaded_in_place(kind, ref):
                continue
            held = set()
            if (kind, namespace, ref) in own:
                canonical = json.dumps(
                    own[(kind, namespace, ref)], sort_keys=True, separators=(",", ":")
                )
                inputs.append(f"{kind}/{ref}\0{canonical}")
                # A ConfigMap can hold a secret placeholder too, as traefik's static config
                # holds `${email}`; its text stays put when the key rotates.
                held = set(references(canonical)) & keys
            elif kind == "Secret" and ref in shipped:
                inputs.append(f"{kind}/{ref}\0sops-manifest")
                held = shipped[ref]
            elif kind == "Secret" and ref in outside:
                inputs.append(f"{kind}/{ref}\0outside-role")
                held = set(outside[ref])
                unread.discard(ref)
            for key in sorted(held):
                if key not in source:
                    raise RenderError(
                        f"{tag}: {name} reads {kind} {ref}, whose key {key} has no line in "
                        "cluster-vars.source; cluster_vars.py write (operator-only) adds it"
                    )
                inputs.append(f"{key}\0{source[key]}")
        if inputs:
            values[name] = hashlib.sha256("\n".join(inputs).encode()).hexdigest()
    if unread:
        raise RenderError(
            f"{tag}: OUTSIDE_SECRETS names {sorted(unread)}, which no restarted workload "
            "reads"
        )
    return values


def reloaded_in_place(kind: str, name: str) -> bool:
    """Whether ConfigMap `name` is one its reader re-reads in place (`RELOADED_IN_PLACE`)."""
    return kind == "ConfigMap" and any(
        fnmatch.fnmatchcase(name, pattern) for pattern in RELOADED_IN_PLACE
    )


def _child(node: yaml.Node | None, key: str) -> yaml.Node | None:
    """The value node under `key` in mapping `node`, or None."""
    if not isinstance(node, yaml.MappingNode):
        return None
    for k, v in node.value:
        if isinstance(k, yaml.ScalarNode) and k.value == key:
            return v
    return None


def _insertion(
    lines: list[str], node: yaml.Node | None, block: list[str], where: str
) -> tuple[int, str]:
    """Where to insert `block` as the first entry of mapping `node`, and the text to insert.

    Raises:
        RenderError: `node` is a flow mapping, an empty one, or its first key does not open
            its own line, so no line can be inserted without reformatting the document.
    """
    if not isinstance(node, yaml.MappingNode) or node.flow_style or not node.value:
        raise RenderError(f"{where}: the mapping to extend is not block style")
    mark = node.value[0][0].start_mark
    if lines[mark.line][: mark.column].strip():
        raise RenderError(f"{where}: the mapping's first key does not open a line")
    indent = " " * mark.column
    return mark.line, "".join(f"{indent}{line}\n" for line in block)


def stamp(text: str, values: Mapping[str, str], where: str) -> str:
    """`text` with `checksum/restart` on the pod template of each workload in `values`.

    Every other byte of `text` is kept. A workload missing from `text` is left alone.

    Raises:
        RenderError: A workload already carries the annotation, or its template is in a
            shape `_insertion` cannot extend.
    """
    if not values:
        return text
    lines = text.splitlines(keepends=True)
    inserts = []
    for doc in yaml.compose_all(text, Loader=yaml.SafeLoader):
        kind = _child(doc, "kind")
        name = _child(_child(doc, "metadata"), "name")
        if not (
            isinstance(kind, yaml.ScalarNode)
            and kind.value in WORKLOAD_KINDS
            and isinstance(name, yaml.ScalarNode)
            and name.value in values
        ):
            continue
        value = f'{RESTART_ANNOTATION}: "{values[name.value]}"'
        template = _child(_child(doc, "spec"), "template")
        metadata = _child(template, "metadata")
        annotations = _child(metadata, "annotations")
        label = f"{where} {kind.value}/{name.value}"
        if metadata is None:
            block = ["metadata:", "  annotations:", f"    {value}"]
            inserts.append(_insertion(lines, template, block, label))
        elif annotations is None:
            block = ["annotations:", f"  {value}"]
            inserts.append(_insertion(lines, metadata, block, label))
        elif _child(annotations, RESTART_ANNOTATION) is not None:
            raise RenderError(f"{label} already carries {RESTART_ANNOTATION}")
        else:
            inserts.append(_insertion(lines, annotations, [value], label))
    for line, block in sorted(inserts, reverse=True):
        lines.insert(line, block)
    return "".join(lines)


def source_digests(source_file: Path) -> dict[str, str]:
    """Each key `cluster-vars.source` records mapped to its digest; empty when it is absent.

    `restart_values` hashes these, so a rotated Secret value moves `checksum/restart`.
    """
    if not source_file.exists():
        return {}
    return {
        key: line.digest for key, line in parse_source(source_file.read_text()).items()
    }
