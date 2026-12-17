"""Guards for the prune label an armed role renders.

`scripts/renderer/builders/role.py:texts` stamps the label onto every document an armed
role's builder returns. Flux's own inventory
decides what it prunes, so the label names the role on each live object.

Run: uv run pytest tests/deploy/test_manifests_prune.py
"""

import pytest
from _helpers import K8S_ROLES
from renderer.renderer_lib.task_inputs import render_defaults
from _k8s_render import rendered_texts
from lib import yaml_fast
from lib.json_types import as_object
from lib.k8s_roles import MANIFESTS_PRUNE_DEFAULT, k8s_tags
from renderer.template_filters.role_label import ROLE_LABEL, label_documents


# Each opts out by an operator decision recorded as a DECIDED marker in its defaults.
_UNARMED_ROLES = frozenset({"authelia", "nut"})


def _armed_roles() -> dict[str, dict]:
    """Each armed role and its render defaults; a role omitting the flag takes the default."""
    armed = {}
    for tag in k8s_tags():
        defaults = render_defaults(K8S_ROLES / tag)
        if defaults.get("manifests_prune", MANIFESTS_PRUNE_DEFAULT) is True:
            armed[tag] = defaults
    return armed


_ARMED_ROLES = frozenset(_armed_roles())


def test_every_caller_arms_the_prune_but_the_decided_exclusions() -> None:
    """zot, armed by the default, and observability, armed in its own namespace, are the
    named members: a census that stopped finding the tags would pass on an empty set."""
    callers = k8s_tags()
    assert {"zot", "observability"} <= _ARMED_ROLES
    assert callers - _ARMED_ROLES == _UNARMED_ROLES, (
        f"unarmed callers {sorted(callers - _ARMED_ROLES)} differ from the decided exclusions "
        f"{sorted(_UNARMED_ROLES)}. A role is armed unless it sets `manifests_prune: false`; "
        "excluding one needs an operator decision and a DECIDED marker in its defaults."
    )


@pytest.mark.parametrize(
    ("docs", "role", "reason"),
    [
        ([], "widget", "rendered no document"),
        ([{"kind": "Service"}], "", "needs the role name"),
        ([{"metadata": {"name": "w"}}], "widget", "no `kind`"),
        (
            [{"kind": "Service", "metadata": {"labels": {ROLE_LABEL: "gadget"}}}],
            "widget",
            "already carries",
        ),
    ],
    ids=["empty-render", "no-role", "no-kind", "held-by-another-role"],
)
def test_a_document_set_the_prune_cannot_own_is_flagged(docs, role, reason) -> None:
    with pytest.raises(ValueError, match=reason):
        label_documents(docs, role)


def test_the_label_lands_on_metadata_and_nowhere_else() -> None:
    """A Deployment's selector and pod-template labels stay as built, so no pod rolls."""
    pod_labels = {"app": "w"}
    doc = {
        "kind": "Deployment",
        "metadata": {"name": "w", "labels": {"tier": "web"}},
        "spec": {
            "selector": {"matchLabels": dict(pod_labels)},
            "template": {"metadata": {"labels": dict(pod_labels)}},
        },
    }
    label_documents([doc], "widget")
    assert doc["metadata"]["labels"] == {"tier": "web", ROLE_LABEL: "widget"}
    assert doc["spec"]["selector"]["matchLabels"] == pod_labels
    assert doc["spec"]["template"]["metadata"]["labels"] == pod_labels


def test_every_armed_render_carries_the_label() -> None:
    """The selector filters the apply, so an unlabelled document would stop being applied.

    bazarr's claim and maintainerr's default Service are the named members.
    """
    armed = _armed_roles()
    seen = set()
    for role, name, text in rendered_texts():
        deferred = armed.get(role, {}).get("manifests_deferred_files") or []
        if role not in armed or name in deferred:
            continue
        seen.add((role, name))
        docs: list[dict] = [
            as_object(d, f"{role}/{name}") for d in yaml_fast.safe_load_all(text) if d
        ]
        for doc in docs:
            assert doc["metadata"]["labels"][ROLE_LABEL] == role, f"{role}/{name}"
    assert {
        ("bazarr", "claim-bazarr-config.yaml"),
        ("maintainerr", "service.yaml"),
    } <= seen
