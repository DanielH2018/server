"""Tests for `probe.py takeover <tag>`, the census of fields Flux's first apply strips (D5.1g).

The red half is speedtest. Its `kubectl-rollout` entry below is copied from the live read of
2026-10-16 (`kubectl -n homelab get deploy speedtest -o json --show-managed-fields`), and the
`kubectl-client-side-apply` entry is that read cut to one field of each `fieldsV1` key shape.
Values are placeholders: the census reads paths only.
"""

import argparse
import copy
from collections import Counter
import json

import pytest
from typing import Any


from diagnostics.probe_lib import takeover as tk
from diagnostics.probe_lib.core import Unreadable
from lib.json_types import JsonObject, JsonValue, as_list, as_object

RESTARTED_AT = "spec.template.metadata.annotations.kubectl.kubernetes.io/restartedAt"

ROLLOUT_ENTRY: JsonObject = {
    "apiVersion": "apps/v1",
    "fieldsType": "FieldsV1",
    "fieldsV1": {
        "f:spec": {
            "f:template": {
                "f:metadata": {
                    "f:annotations": {
                        ".": {},
                        "f:kubectl.kubernetes.io/restartedAt": {},
                    }
                }
            }
        }
    },
    "manager": "kubectl-rollout",
    "operation": "Update",
    "time": "2026-10-04T22:26:17Z",
}

CONTAINER = 'k:{"name":"speedtest"}'

CLIENT_SIDE_APPLY_ENTRY: dict[str, Any] = {
    "apiVersion": "apps/v1",
    "fieldsType": "FieldsV1",
    "fieldsV1": {
        "f:metadata": {
            "f:annotations": {
                ".": {},
                "f:kubectl.kubernetes.io/last-applied-configuration": {},
            },
        },
        "f:spec": {
            "f:replicas": {},
            "f:template": {
                "f:spec": {
                    "f:containers": {
                        CONTAINER: {
                            ".": {},
                            "f:name": {},
                            "f:image": {},
                            "f:env": {
                                'k:{"name":"TZ"}': {
                                    ".": {},
                                    "f:name": {},
                                    "f:value": {},
                                }
                            },
                            "f:ports": {
                                'k:{"containerPort":80,"protocol":"TCP"}': {
                                    ".": {},
                                    "f:containerPort": {},
                                    "f:protocol": {},
                                }
                            },
                            "f:terminationMessagePath": {},
                        }
                    },
                    "f:dnsPolicy": {},
                }
            },
        },
    },
    "manager": "kubectl-client-side-apply",
    "operation": "Update",
    "time": "2026-10-04T22:20:00Z",
}

STATUS_ENTRY: JsonObject = {
    "apiVersion": "apps/v1",
    "fieldsType": "FieldsV1",
    "fieldsV1": {"f:status": {"f:replicas": {}}},
    "manager": "k3s",
    "operation": "Update",
    "subresource": "status",
}


def _at(doc, *keys) -> JsonObject:
    """The object `keys` reach from `doc`."""
    for key in keys:
        doc = as_object(doc[key], key)
    return doc


def _managed_fields(live) -> list[JsonValue]:
    return as_list(_at(live, "metadata")["managedFields"], "managedFields")


def _container(doc) -> JsonObject:
    containers = as_list(
        _at(doc, "spec", "template", "spec")["containers"], "containers"
    )
    return as_object(containers[0], "container")


def _render() -> JsonObject:
    """speedtest's Deployment as the placeholder render writes it, cut to the fixture's fields."""
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "speedtest", "namespace": "homelab"},
        "spec": {
            "replicas": 1,
            "template": {
                "spec": {
                    "containers": [
                        {
                            "name": "speedtest",
                            "image": "speedtest-image",
                            "env": [{"name": "TZ", "value": "zone"}],
                            "ports": [{"containerPort": 80}],
                        }
                    ]
                }
            },
        },
    }


def _live(*extra_entries) -> JsonObject:
    """The live Deployment: the render as last applied, plus the managed-field entries."""
    render = _render()
    live = copy.deepcopy(render)
    metadata = _at(live, "metadata")
    metadata["annotations"] = {tk.LAST_APPLIED: json.dumps(render)}
    metadata["managedFields"] = [
        ROLLOUT_ENTRY,
        CLIENT_SIDE_APPLY_ENTRY,
        STATUS_ENTRY,
        *extra_entries,
    ]
    return live


def _entry(manager, fields, operation="Update", subresource=None):
    entry = {"manager": manager, "operation": operation, "fieldsV1": fields}
    if subresource:
        entry["subresource"] = subresource
    return entry


def _listed(live, render):
    stripped = tk.stripped_paths(live, render)
    defaulted = tk.server_defaulted(stripped, live, render)
    return sorted(tk.format_path(p) for p in stripped if p not in defaulted)


def test_the_cleanup_list_is_kustomize_controllers_four_entries():
    assert tk.CLEANUP_MANAGERS == (
        ("kubectl", "Apply"),
        ("kubectl", "Update"),
        ("before-first-apply", "Update"),
        ("kustomize-controller", "Update"),
    )


def test_speedtests_rollout_restartedat_is_flagged():
    assert _listed(_live(), _render()) == [RESTARTED_AT]
    assert tk.rolls("Deployment", tk.stripped_paths(_live(), _render()))


def test_a_restartedat_the_render_declares_is_clean():
    render = _render()
    _at(render, "spec", "template")["metadata"] = {
        "annotations": {"kubectl.kubernetes.io/restartedAt": "${placeholder}"}
    }
    assert _listed(_live(), render) == []


def test_a_field_k3s_owns_is_clean():
    k3s = _entry("k3s", {"f:spec": {"f:progressDeadlineSeconds": {}}})
    assert _listed(_live(k3s), _render()) == [RESTARTED_AT]


def test_a_field_kubectl_owns_through_the_scale_subresource_is_clean():
    scale = _entry("kubectl", {"f:spec": {"f:paused": {}}}, subresource="scale")
    assert _listed(_live(scale), _render()) == [RESTARTED_AT]


def test_a_field_another_manager_co_owns_is_clean():
    co_owner = copy.deepcopy(ROLLOUT_ENTRY)
    co_owner["manager"] = "deploy@daniel-box"
    assert _listed(_live(co_owner), _render()) == []


def test_a_hand_patch_the_render_omits_is_flagged():
    patch = _entry("kubectl-patch", {"f:spec": {"f:paused": {}}})
    assert _listed(_live(patch), _render()) == ["spec.paused", RESTARTED_AT]


def test_before_first_apply_is_cleaned_only_as_an_update():
    fields = {"f:spec": {"f:paused": {}}}
    assert tk.is_cleaned(_entry("before-first-apply", fields))
    assert not tk.is_cleaned(_entry("before-first-apply", fields, operation="Apply"))


def test_keyed_items_and_defaulted_fields_are_clean():
    """The render declares the container, its env and its port, and the rest are defaults.

    The port's `protocol` key field is a default the render omits, so the keyed match must
    still find the item. `terminationMessagePath` and `dnsPolicy` are server defaults that
    `kubectl-client-side-apply` owns from the create and the last-applied config never held.
    """
    stripped = tk.stripped_paths(_live(), _render())
    defaulted = {
        tk.format_path(p) for p in tk.server_defaulted(stripped, _live(), _render())
    }
    assert defaulted == {
        "spec.template.spec.containers[name=speedtest].ports[containerPort=80,protocol=TCP]"
        ".protocol",
        "spec.template.spec.containers[name=speedtest].terminationMessagePath",
        "spec.template.spec.dnsPolicy",
    }


def test_a_field_the_last_applied_config_holds_and_the_render_dropped_is_flagged():
    """An undeployed render change: the last apply set `revisionHistoryLimit`, the render no longer does."""
    render = _render()
    live = _live()
    applied = copy.deepcopy(render)
    _at(applied, "spec")["revisionHistoryLimit"] = 3
    _at(live, "metadata", "annotations")[tk.LAST_APPLIED] = json.dumps(applied)
    entry = copy.deepcopy(CLIENT_SIDE_APPLY_ENTRY)
    entry["fieldsV1"]["f:spec"]["f:revisionHistoryLimit"] = {}
    _managed_fields(live)[1] = entry
    assert _listed(live, render) == ["spec.revisionHistoryLimit", RESTARTED_AT]


@pytest.mark.parametrize(
    ("image", "held", "listed"),
    [
        ("repo/app:latest@sha256:abc", "Always", False),
        ("repo/app", "Always", False),
        ("repo/app:1.2@sha256:abc", "IfNotPresent", False),
        ("repo/app@sha256:abc", "IfNotPresent", False),
        ("repo/app:1.2", "Always", True),
    ],
)
def test_an_image_pull_policy_is_a_default_only_when_the_render_implies_it(
    image, held, listed
):
    render = _render()
    _container(render)["image"] = image
    live = _live()
    _container(live)["imagePullPolicy"] = held
    entry = copy.deepcopy(CLIENT_SIDE_APPLY_ENTRY)
    entry["fieldsV1"]["f:spec"]["f:template"]["f:spec"]["f:containers"][CONTAINER][
        "f:imagePullPolicy"
    ] = {}
    _managed_fields(live)[1] = entry
    path = "spec.template.spec.containers[name=speedtest].imagePullPolicy"
    assert (path in _listed(live, render)) is listed


def test_without_a_last_applied_config_a_default_stays_listed():
    live = _live()
    del _at(live, "metadata")["annotations"]
    assert "spec.template.spec.dnsPolicy" in _listed(live, _render())


def test_a_set_value_the_render_declares_is_clean():
    finalizer = 'v:"kubernetes.io/pvc-protection"'
    entry = _entry(
        "kubectl-client-side-apply", {"f:metadata": {"f:finalizers": {finalizer: {}}}}
    )
    render: JsonObject = {"metadata": {"finalizers": ["kubernetes.io/pvc-protection"]}}
    live: JsonObject = {"metadata": {"managedFields": [entry]}}
    assert tk.stripped_paths(live, render) == {}
    assert len(tk.stripped_paths(live, {"metadata": {"finalizers": []}})) == 1


def _ns(tag="speedtest"):
    return argparse.Namespace(tag=tag)


def test_run_prints_the_census_and_reports_a_forbidden_read(capsys):
    role: JsonObject = {
        "kind": "ClusterRole",
        "apiVersion": "rbac.authorization.k8s.io/v1",
        "metadata": {"name": "r"},
    }
    secret: JsonObject = {
        "kind": "Secret",
        "apiVersion": "v1",
        "metadata": {"name": "s", "namespace": "homelab"},
    }

    def render(tag, out) -> list[JsonObject]:
        return [_render(), role, secret]

    def read(_cluster, doc):
        if doc["kind"] == "ClusterRole":
            raise tk.ReadForbidden("Error from server (Forbidden)")
        return _live()

    code = tk.run_takeover(_ns(), render=render, read=read)
    out = capsys.readouterr().out
    assert code == 0
    assert f"    {RESTARTED_AT}  (kubectl-rollout)" in out
    assert "presumed server defaults, inferred and not measured (3):" in out
    assert "      spec.template.spec.dnsPolicy" in out
    assert "ClusterRole r: not readable by the read-only ServiceAccount" in out
    assert "Secret homelab/s: skipped" in out


def test_an_unreadable_object_is_handed_to_the_operators_census():
    role: JsonObject = {
        "kind": "Role",
        "metadata": {"name": "r", "namespace": "homelab"},
    }

    def live_of(doc):
        if doc["kind"] == "Role":
            raise tk.ReadForbidden("Error from server (Forbidden)")
        return _live()

    text, _ = tk.census("t", [_render(), role], live_of)
    assert text.splitlines()[-1] == (
        "1 object(s) not checked; the operator runs scripts/dev/takeover_census.py "
        "(H1.1j) with the admin kubeconfig over them: Role homelab/r"
    )
    text, _ = tk.census("t", [_render()], live_of)
    assert "not checked" not in text


def test_a_tag_with_no_live_object_is_unreadable_not_clean():
    with pytest.raises(Unreadable):
        tk.run_takeover(
            _ns(), render=lambda tag, out: [_render()], read=lambda c, d: None
        )


VENDORED_TAGS = {
    "traefik-crds": ("CustomResourceDefinition", None, "ingressroutes.traefik.io"),
    "metallb": ("Deployment", "metallb-system", "controller"),
    "longhorn": ("DaemonSet", "longhorn-system", "longhorn-manager"),
}


def _identity(doc):
    meta = doc.get("metadata") or {}
    return (doc.get("kind"), meta.get("namespace"), meta.get("name"))


def _kustomized_objects(out, tag):
    """The objects each rendered kustomization lists under `resources`, never `patches`.

    The kustomization is the renderer's own output and names what Flux applies, so it is the
    oracle for what the census must compare. A patch is not an object of its own, and it
    names the object it patches, so the count of each identity is what keeps it out.
    """
    from lib import yaml_fast

    found = Counter()
    for directory in (out / "cluster" / tag, out / "cluster" / f"{tag}-deferred"):
        kustomization = directory / "kustomization.yaml"
        if not kustomization.is_file():
            continue
        listing: dict = as_object(
            yaml_fast.safe_load(kustomization.read_text()), "kustomization.yaml"
        )
        for resource in listing["resources"]:
            for doc in yaml_fast.safe_load_all((directory / resource).read_text()):
                if doc:
                    found[_identity(doc)] += 1
    return found


@pytest.mark.parametrize("tag", sorted(VENDORED_TAGS))
def test_render_tag_returns_every_object_the_kustomization_applies(tag, tmp_path):
    docs = tk.render_tag(tag, tmp_path)
    expected = _kustomized_objects(tmp_path, tag)
    assert VENDORED_TAGS[tag] in expected, f"{tag}'s render lost its upstream file"
    assert Counter(_identity(d) for d in docs) == expected


def _upstream_crd_names():
    """The CRD names traefik-crds' vendored files declare, read from the role, not the render."""
    from lib import yaml_fast
    from lib.repo_paths import K8S_ROLES

    docs: list[dict] = [
        as_object(doc, path.name)
        for path in sorted(
            (K8S_ROLES / "traefik-crds" / "files" / "upstream").glob("*")
        )
        for doc in yaml_fast.safe_load_all(path.read_text())
        if doc
    ]
    return sorted(
        doc["metadata"]["name"]
        for doc in docs
        if doc.get("kind") == "CustomResourceDefinition"
    )


def test_takeover_of_a_vendored_only_tag_lists_the_live_crds_it_compares(capsys):
    """`probe.py takeover traefik-crds` compares each live CRD rather than none."""
    names = _upstream_crd_names()
    assert any(n == "ingressroutes.traefik.io" for n in names)

    def read(_cluster, doc):
        # A live CRD that only kustomize-controller's own apply would own: nothing to strip.
        return {
            "apiVersion": doc.get("apiVersion"),
            "kind": doc.get("kind"),
            "metadata": {"name": doc["metadata"]["name"], "managedFields": []},
            "spec": doc.get("spec"),
        }

    try:
        code = tk.run_takeover(_ns("traefik-crds"), read=read)
    except Unreadable:
        code = None
    lines = capsys.readouterr().out.splitlines()
    for name in names:
        assert f"  CustomResourceDefinition {name}: strips nothing" in lines
    assert f"across {len(names)} live object(s)" in lines[-1]
    assert code == 0
