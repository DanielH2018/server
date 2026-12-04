"""The schema refresher: the tag it derives, what it keeps of a file, and the CRDs it reads.

Run: uv run pytest scripts/validate/tests/renders/test_refresh_vendored_schemas.py
"""

import json

import pytest

from validate.refresh_vendored_schemas import (
    SCHEMA_DIR,
    VENDORED,
    crd_manifests,
    kubernetes_tag,
    served_crd_schemas,
    vendor_core_file,
    vendor_crd_schema,
    without_descriptions,
)


def test_the_kubernetes_tag_is_the_k3s_version_without_its_suffix():
    assert kubernetes_tag("x: 1\nk3s_version: v1.36.4+k3s1\n") == "v1.36.4"


def test_a_defaults_file_with_no_k3s_version_is_refused():
    with pytest.raises(ValueError, match="k3s_version not found"):
        kubernetes_tag("k3s_channel: stable\n")


def test_descriptions_are_dropped_but_a_field_named_description_stays():
    schema = {
        "description": "an object",
        "properties": {
            "description": {"type": "string", "description": "the field's own text"}
        },
    }
    assert without_descriptions(schema) == {
        "properties": {"description": {"type": "string"}}
    }


def _upstream(schemas: dict) -> bytes:
    return json.dumps(
        {"paths": {"/x": {}}, "components": {"schemas": schemas}}
    ).encode()


def test_a_self_contained_file_is_vendored_as_schemas_only():
    body = _upstream(
        {
            "A": {
                "description": "d",
                "properties": {"b": {"$ref": "#/components/schemas/B"}},
            },
            "B": {"type": "string"},
        }
    )
    vendored = json.loads(vendor_core_file(body))
    assert vendored == {
        "components": {
            "schemas": {
                "A": {"properties": {"b": {"$ref": "#/components/schemas/B"}}},
                "B": {"type": "string"},
            }
        }
    }


def test_a_ref_outside_the_file_is_refused():
    body = _upstream(
        {"A": {"properties": {"b": {"$ref": "#/components/schemas/Missing"}}}}
    )
    with pytest.raises(ValueError, match="outside the file"):
        vendor_core_file(body)


def test_a_crd_schema_is_keyed_by_group_lowercased_kind_and_version(tmp_path):
    manifest = tmp_path / "crds.yaml"
    manifest.write_text(
        "kind: ConfigMap\n"
        "---\n"
        "kind: CustomResourceDefinition\n"
        "spec:\n"
        "  group: example.com\n"
        "  names: {kind: Widget}\n"
        "  versions:\n"
        "    - name: v1\n"
        "      schema: {openAPIV3Schema: {type: object}}\n"
        "    - name: v2\n"
        "      schema: {openAPIV3Schema: {type: string}}\n"
    )
    assert served_crd_schemas([manifest]) == {
        ("example.com", "widget", "v1"): {"type": "object"},
        ("example.com", "widget", "v2"): {"type": "string"},
    }


def test_every_vendored_crd_schema_matches_its_manifest():
    # fact: k8s/roles/flux/CLAUDE.md#`files/gotk-components.yaml` is generated, never hand-edited: regenerate it to bump Flux
    # fact: k8s/roles/traefik-crds/CLAUDE.md#At a glance
    served = served_crd_schemas(crd_manifests())
    stale = [
        f"{group}/{kind}_{version}"
        for group, kind, version in VENDORED
        if (SCHEMA_DIR / group / f"{kind}_{version}.json").read_bytes()
        != vendor_crd_schema(served[(group, kind, version)])
    ]
    assert not stale, (
        f"{stale} differ from the CRD their role vendors; run "
        "uv run python scripts/validate/refresh_vendored_schemas.py"
    )
