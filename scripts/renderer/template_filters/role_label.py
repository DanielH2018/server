"""The filter stamping `homelab/role: <service>` onto every object a render produced.

`kubectl apply --prune -l homelab/role=<service>` prunes an armed role's dropped objects.
The selector does two jobs there. It decides which live
objects the prune may delete, and it also FILTERS THE APPLY: kubectl applies only the
documents in the directory that carry the label and skips the rest without a word. So every
document an armed role stages must carry the label, its Secrets and claims included, or the
deploy stops applying that object while still reporting green.

Hand-writing the label into each template does not work. The shared `service.yaml` and
`ingressroute.yaml` defaults serve dozens of roles, so the label
cannot be a literal in them. Stamping it here, after the template renders, needs no template
edit at all.

The filter also refuses an empty render. A template whose output holds no object would leave
the prune deleting every live object that file used to declare.

Only `metadata.labels` changes. A Deployment's `spec.selector` and pod-template labels stay as
rendered, so labelling a workload rolls no pods and touches no Service selector.

`lib.guard_jinja_env` registers it so a `ValueError` fails the render as
`FilterError("homelab_role_label: ...")` before any apply.
"""

import yaml
from lib import yaml_fast
from renderer.renderer_lib.manifest_yaml import GO_YAML_NON_STRING

ROLE_LABEL = "homelab/role"

# A string go-yaml would not read as one is double-quoted. A scalar the template wrote PLAIN
# (`defaultMode: 0o444`) is kept as `_GoPlain` and written back plain, since quoting it would
# fail the apply.


class _GoPlain(str):
    """A plain scalar PyYAML read as a string and go-yaml reads as a number or a bool."""


# Uses libyaml's parser where PyYAML's wheel ships it.
class _Loader(yaml_fast.Loader):
    """SafeLoader that marks a plain scalar go-yaml would not read as a string."""


def _construct_str(loader: yaml.SafeLoader, node: yaml.ScalarNode) -> str:
    value = loader.construct_scalar(node)
    # A plain scalar's style is None from PyYAML's parser and "" from libyaml's.
    if not node.style and GO_YAML_NON_STRING.fullmatch(value):
        return _GoPlain(value)
    return value


_Loader.add_constructor("tag:yaml.org,2002:str", _construct_str)


# DECIDED: PyYAML's emitter, not libyaml's. CSafeDumper quotes 24 of the repo's manifests
# differently, which would change every checksum annotation over them.
class _Dumper(yaml.SafeDumper):
    """SafeDumper that writes a multi-line string as a `|` block, as a template would."""


def _represent_str(dumper: yaml.SafeDumper, data: str) -> yaml.ScalarNode:
    if "\n" in data:
        style = "|"
    elif GO_YAML_NON_STRING.fullmatch(data):
        style = '"'
    else:
        style = None
    return dumper.represent_scalar("tag:yaml.org,2002:str", data, style=style)


def _represent_go_plain(dumper: yaml.SafeDumper, data: _GoPlain) -> yaml.ScalarNode:
    return dumper.represent_scalar("tag:yaml.org,2002:str", str(data), style=None)


_Dumper.add_representer(str, _represent_str)
_Dumper.add_representer(_GoPlain, _represent_go_plain)


def label_documents(docs: list, role: str) -> None:
    """Set `metadata.labels["homelab/role"] = role` on every document of `docs`, in place.

    Raises:
        ValueError: `docs` is empty, a document is not a Kubernetes object, or a document
            already carries the label with a different value. The last one would hand that
            object to another role's prune.
    """
    if not role:
        raise ValueError("needs the role name to stamp")
    if not docs:
        raise ValueError(
            f"a manifest for {role} rendered no document. Pruning after an empty render "
            "would delete every live object the file used to declare, so the render is "
            "refused before the apply"
        )
    for doc in docs:
        if not isinstance(doc, dict) or "kind" not in doc:
            raise ValueError(
                f"a manifest for {role} rendered a document with no `kind`, which "
                "is not a Kubernetes object"
            )
        metadata = doc.get("metadata")
        if not isinstance(metadata, dict):
            metadata = doc["metadata"] = {}
        labels = metadata.get("labels")
        if not isinstance(labels, dict):
            labels = metadata["labels"] = {}
        held = labels.get(ROLE_LABEL)
        if held is not None and held != role:
            raise ValueError(
                f"{doc['kind']}/{metadata.get('name', '?')} already carries "
                f"{ROLE_LABEL}={held}, and {role} renders it. Two roles labelling one "
                "object would let either role's prune delete it"
            )
        labels[ROLE_LABEL] = role


def homelab_role_label(text: str, role: str) -> str:
    """`text` re-serialised with `metadata.labels["homelab/role"] = role` on every document.

    Raises ValueError where `label_documents` does.
    """
    docs = [doc for doc in yaml.load_all(str(text), Loader=_Loader) if doc is not None]
    label_documents(docs, role)
    return yaml.dump_all(
        docs, Dumper=_Dumper, sort_keys=False, default_flow_style=False, width=4096
    )
