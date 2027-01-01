"""`checksum/restart`: the pod annotation that rolls a flux-owned workload (target slice D3.3c).

The renderer stamps `checksum/restart` on the pod template of every Deployment, DaemonSet and
StatefulSet of a flux-owned tag that reads a ConfigMap or Secret, and the pod rolls when the
value moves. A role's builder opts a workload out by naming it in `NO_RESTART`, with the
reason a change to its config must not roll it (`opted_out`).

A workload's value is one SHA-256 over:

- each ConfigMap and Secret its pod template names through `envFrom`, `env[].valueFrom` or
  `volumes`, from the tag's own placeholder-form render, re-serialised in canonical form. An
  embedded file whose key ends in `.yaml` or `.yml` counts as its YAML parse events, so a
  comment or layout edit moves nothing, in the manifest or in that file. Any other embedded
  file, and one that does not parse, counts as its text. A pod reads only its own namespace,
  so a same-named object in another namespace is no input;
- the ciphertext digest of every secret key those ConfigMaps and Secrets reference as
  `${key}`, because the placeholder text does not move when the key rotates;
- for a Secret the role lists in `render_sops_manifests`, the ciphertext digest of its secrets;
- for a Secret another role renders, the ciphertext digest of each key the builder's
  `OUTSIDE_SECRETS` lists for it (`outside_secrets`). pihole-exporter
  reads `pihole_password` from the pihole role's `pihole-env` this way.

A ConfigMap whose name matches `RELOADED_IN_PLACE` is never an input: its reader re-reads
the mount by itself, so an edit to it rolls nothing.

A workload that names no ConfigMap or Secret of its own render gets no annotation. `stamp` finds
a workload by name alone, so a name that two workloads of one render share is refused. `stamp` inserts the annotation as text, at the place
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

from lib import yaml_fast
from renderer.renderer_lib.documents import parse_documents
from lib.repo_paths import K8S_ROLES, builder_constant
from renderer.renderer_lib.environment import RenderError
from renderer.renderer_lib.placeholders import Sentinels, references
from renderer.renderer_lib.pod_names import (
    WORKLOAD_KINDS,
    pod_references,
    pod_template,
)

RESTART_ANNOTATION = "checksum/restart"
# DECIDED: these ConfigMaps never move `checksum/restart`. Their reader re-reads the mount by
# itself, and a roll of any of these readers costs an outage, because each is `Recreate`.
# `pod_references` still reports them, for the outside-role reference test.
RELOADED_IN_PLACE = (
    "grafana-dashboards-*",
    "loki-homelab-rules",
    "prometheus-config",
    "prometheus-rules",
)
# The parse-event fields that say how a YAML text is laid out, not what it sets.
_LAYOUT = frozenset({"start_mark", "end_mark", "explicit", "flow_style"})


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

    The keys are secret names.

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


def sops_secrets(sops: Mapping[str, str | None], keys: Iterable[str]) -> dict[str, set]:
    """Each Secret name a `render_sops_manifests` entry renders, mapped to its keys.

    Args:
        sops: Each entry's sentinel render, as `PlaceholderRender.sops_manifests` holds it.
        keys: Every secret name (`secret_store.names`).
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
        keys: Every secret name (`secret_store.names`).
        source: Each secret's ciphertext digest (`secret_store.digests`).
        sops: The tag's `render_sops_manifests` entries mapped to their sentinel renders.
        outside: Each Secret another role renders mapped to its keys, as `outside_secrets`
            returns them.
        quiet: The workloads that take no value, as `opted_out` returns them.

    Raises:
        RenderError: Two workloads share a name, `quiet` names no rendered workload, a
            ConfigMap or Secret a workload names references a key that `source` does not
            hold, so a rotation of it would roll nothing, or no workload reads an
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
                doc = own[(kind, namespace, ref)]
                inputs.append(f"{kind}/{ref}\0{_canonical(_settings(kind, doc))}")
                # A ConfigMap can hold a secret placeholder too, as traefik's static config
                # holds `${email}`; its text stays put when the key rotates.
                held = set(references(_canonical(doc))) & keys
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
                        f"{tag}: {name} reads {kind} {ref}, whose key {key} has no file; "
                        f"`secret.py set {key}` writes it"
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


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _settings(kind: str, doc: dict) -> dict:
    """ConfigMap or Secret `doc` with each embedded YAML file as what it sets."""
    field = "data" if kind == "ConfigMap" else "stringData"
    if not (files := doc.get(field)):
        return doc
    return {
        **doc,
        field: {
            name: _events(text) if name.endswith((".yaml", ".yml")) else text
            for name, text in files.items()
        },
    }


def _events(text: str) -> object:
    """The YAML parse events of `text`, or `text` itself when it does not parse.

    Events keep each scalar's source text, tag and quoting and resolve no type, so two texts
    with equal events read the same to a YAML 1.1 and a 1.2 reader, and no comment is in them.
    """
    try:
        events = list(yaml.parse(text, Loader=yaml_fast.Loader))
    except yaml.YAMLError:
        return text
    return [
        [type(e).__name__, {k: v for k, v in vars(e).items() if k not in _LAYOUT}]
        for e in events
    ]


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
    for doc in yaml.compose_all(text, Loader=yaml_fast.Loader):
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
