#!/usr/bin/env python3
"""Schema validation for a rendered k8s object: the core OpenAPI check and the CRD check.

The core half reads Kubernetes' own per-group OpenAPI v3 files, which
``refresh_vendored_schemas.py`` vendors under ``scripts/validate/schemas/`` from the
``kubernetes/kubernetes`` tag that ``k3s_version`` names, so a new minor is checkable the day k3s
ships it rather than when a third-party package republishes it.

The CRD half reads each CustomResourceDefinition from the upstream manifest the cluster applies it
from, so the check validates against the CRD the cluster serves at the pinned release.
"""

import enum
import functools
import json
import re
from pathlib import Path
from typing import Final, Literal

import jsonschema
import jsonschema.exceptions
import jsonschema.protocols
import jsonschema.validators

from lib import yaml_fast
from lib.json_types import JsonObject, JsonValue, as_list, as_object
from lib.repo_paths import K8S_ROLES, SCRIPTS

__all__ = [
    "CORE_SCHEMA_DIR",
    "K8S_SCHEMA_VERSION",
    "NO_SCHEMA",
    "crd_schema_error",
    "core_schema_file",
    "normalise_octal",
    "schema_error",
    "strict_schema",
]

# Must track the cluster: validating a 1.37 field against 1.36 schemas reports a good manifest as
# invalid, and a removed field passes. A test ties this and the vendored tag to k3s_version.
K8S_SCHEMA_VERSION = "1.37"

_OCTAL_LITERAL = re.compile(r"^0o[0-7]+$")


class _NoSchema(enum.Enum):
    """The type of `NO_SCHEMA`: a one-member enum, so `is NO_SCHEMA` narrows a return type."""

    NO_SCHEMA = enum.auto()


# Returned by schema_error for a kind the upstream OpenAPI spec does not describe — a CRD.
NO_SCHEMA: Final = _NoSchema.NO_SCHEMA


def normalise_octal(node: JsonValue) -> JsonValue:
    """Convert YAML-1.2 octal literals (``0o444``) to the ints kubectl reads them as.

    PyYAML implements YAML **1.1**, where ``0o444`` is not a number and parses as the STRING
    "0o444"; the parser behind ``kubectl`` reads it as 292. So a manifest that is correct live
    arrives here with a string in an integer field, and the schema check would report four
    perfectly good ``defaultMode: 0o444`` volumes as type errors.

    This is not a guess about which parser wins: live objects rendered from such a template
    carried ``secret.defaultMode: 292``, which is 0444.

    (The comment above mosquitto's ``defaultMode: 288`` claims the opposite, that kubectl reads
    ``0o440`` as a string. The live values disagree with it. Decimal is still the unambiguous
    spelling and mosquitto is fine as it stands, so nothing is changed there — but do not take
    that comment as the reason to avoid octal literals.)
    """
    if isinstance(node, dict):
        return {k: normalise_octal(v) for k, v in node.items()}
    if isinstance(node, list):
        return [normalise_octal(v) for v in node]
    if isinstance(node, str) and _OCTAL_LITERAL.match(node):
        return int(node, 8)
    return node


CORE_SCHEMA_DIR = (
    SCRIPTS / "validate" / "schemas" / "kubernetes.io" / f"v{K8S_SCHEMA_VERSION}"
)


def core_schema_file(api_version: str) -> Path:
    """The vendored OpenAPI v3 file for a core apiVersion, named as upstream names it.

    ``v1`` is ``api__v1_openapi.json`` and ``apps/v1`` is ``apis__apps__v1_openapi.json``, the
    layout of ``api/openapi-spec/v3/`` in the kubernetes/kubernetes repo. The path is returned
    whether or not the file exists; a CRD's group has none.
    """
    if "/" not in api_version:
        return CORE_SCHEMA_DIR / f"api__{api_version}_openapi.json"
    group, _, version = api_version.partition("/")
    return CORE_SCHEMA_DIR / f"apis__{group}__{version}_openapi.json"


def strict_schema(node: object, *, root: bool = True, nullable: bool = True) -> object:
    """Kubernetes' OpenAPI schema made strict, as kubernetes-validate's ``-strict`` set was.

    Two changes, and only these two, because they are the whole difference between the upstream
    spec and a ``-strict`` set:

    - ``additionalProperties: false`` on every object that lists ``properties`` and sets no
      ``additionalProperties`` of its own. This is the half that catches a misspelled key. An
      object with no ``properties`` (``RawExtension``, a label map) stays open.
    - every ``type`` also admits ``null``, because the API server treats an explicit null as an
      omitted field. Two places keep their type as written: the root, and a property its object
      lists in ``required``, where null would stand in for the missing field. ``IntOrString``
      and ``Quantity`` are already ``oneOf`` string/integer (string/number) upstream, and get the
      same treatment per branch.

    Keys inside ``properties`` are field names, not keywords, so they are never rewritten.
    """
    if isinstance(node, list):
        return [strict_schema(v, root=False) for v in node]
    if not isinstance(node, dict):
        return node
    required = set(node.get("required") or ())
    out = {}
    for key, value in node.items():
        if key == "properties" and isinstance(value, dict):
            out[key] = {
                name: strict_schema(sub, root=False, nullable=name not in required)
                for name, sub in value.items()
            }
        elif key in ("items", "additionalProperties", "allOf", "oneOf", "anyOf", "not"):
            out[key] = strict_schema(value, root=False)
        elif key == "type" and isinstance(value, str) and not root and nullable:
            out[key] = [value, "null"]
        else:
            out[key] = value
    if "properties" in out and "additionalProperties" not in out:
        out["additionalProperties"] = False
    return out


@functools.cache
def _core_validators(
    path: Path,
) -> dict[tuple[str, str, str], jsonschema.Validator] | None:
    """One validator per group/version/kind in a vendored group file, or None if it is absent.

    Each validator's root is ``{"type": "object", "$ref": <the kind's component>}``, so the
    object itself may not be null even though every component, the kind's own included, is made
    nullable for its nested uses. ``$ref``s resolve against the file's own ``components``, which
    the refresher checks are self-contained.
    """
    if not path.is_file():
        return None
    components = json.loads(path.read_text())["components"]["schemas"]
    strict = {
        name: strict_schema(schema, root=False) for name, schema in components.items()
    }
    validators = {}
    for name, schema in components.items():
        for gvk in schema.get("x-kubernetes-group-version-kind", []):
            root = {
                "$schema": "https://json-schema.org/draft/2020-12/schema",
                "type": "object",
                "$ref": f"#/components/schemas/{name}",
                "components": {"schemas": strict},
            }
            validators[(gvk["group"], gvk["version"], gvk["kind"])] = (
                jsonschema.Draft202012Validator(root)
            )
    return validators


@functools.cache
def _crd_versions(roles: Path) -> dict[tuple[str, str, str], JsonObject]:
    """Every CRD version entry under ``roles``, by (group, kind, version).

    The manifests are each role's ``files/upstream/`` files and the generated Flux install.
    """
    versions = {}
    for path in (
        *sorted(roles.glob("*/files/upstream/*")),
        *roles.glob("flux/files/gotk-components.yaml"),
    ):
        for doc in yaml_fast.safe_load_all(path.read_bytes()):
            if (
                not isinstance(doc, dict)
                or doc.get("kind") != "CustomResourceDefinition"
            ):
                continue
            spec = as_object(doc["spec"], f"{path.name}: spec")
            kind = str(as_object(spec["names"], "names")["kind"])
            for item in as_list(spec["versions"], "versions"):
                version = as_object(item, "version")
                versions[(str(spec["group"]), kind, str(version["name"]))] = version
    return versions


@functools.cache
def _crd_validator(
    roles: Path, gvk: tuple[str, str, str]
) -> jsonschema.protocols.Validator | None:
    """A strict validator (`strict_schema`) for one CRD version, or None if no CRD defines it.

    Checking a schema against its metaschema costs about 0.1s, so a validator is built only for
    a kind something renders, and once.

    Raises:
      jsonschema.SchemaError: the CRD's schema does not meet its metaschema.
    """
    declared = _crd_versions(roles).get(gvk)
    if declared is None:
        return None
    schema = strict_schema(as_object(declared["schema"], "schema")["openAPIV3Schema"])
    assert isinstance(schema, dict)  # strict_schema keeps an object an object
    validator = jsonschema.validators.validator_for(schema)
    validator.check_schema(schema)
    return validator(schema)


def crd_schema_error(
    doc: dict, roles: Path | None = None
) -> str | None | Literal[_NoSchema.NO_SCHEMA]:
    """Validate one custom resource against its CRD, or NO_SCHEMA if no vendored CRD defines it.

    WHAT THIS CATCHES, precisely — it is narrower than it looks and the difference matters.
    The CRD's schema is made strict at load (`strict_schema`), so a misspelled key is
    rejected: ``entrypoints`` for ``entryPoints``, ``middleware`` for ``middlewares``. The CRD
    also requires ``spec.routes`` and each route's ``match``, and it type-checks values. That is
    the same silent class the core check's strictness covers —
    the API server ignores an unknown field, so the object applies clean and the setting simply
    never takes effect.

    An object on a version its CRD marks ``deprecated`` is an error too: the next upstream
    release can drop that version, and the API server then refuses the object.

    WHAT IT DOES NOT CATCH: anything semantic. An https IngressRoute with no ``spec.tls`` is a
    valid document and passes here — ``tls`` is optional in the CRD, because plain-HTTP routes
    are legal. That bug class is `https_route_without_tls`, and it stays the thing that
    catches it.

    Args:
      doc: the object.
      roles: the roles directory whose CRDs apply, `K8S_ROLES` when omitted.
    """
    group, _, version = str(doc.get("apiVersion")).rpartition("/")
    kind = str(doc.get("kind"))
    roles = roles or K8S_ROLES
    gvk = (group, kind, version)
    declared = _crd_versions(roles).get(gvk, {})
    if declared.get("deprecated"):
        warning = declared.get("deprecationWarning", "its CRD marks it deprecated")
        return f"apiVersion {group}/{version} of {kind}: {warning}"
    try:
        validator = _crd_validator(roles, gvk)
    except jsonschema.SchemaError as exc:
        return f"the CRD schema for {group}/{version} {kind} is invalid: {exc.message}"
    if validator is None:
        return NO_SCHEMA
    error = jsonschema.exceptions.best_match(
        validator.iter_errors(normalise_octal(doc))
    )
    if error is None:
        return None
    where = ".".join(str(p) for p in error.absolute_path) or "<root>"
    return f"{where}: {error.message}"


def schema_error(doc: dict) -> str | None | Literal[_NoSchema.NO_SCHEMA]:
    """Validate one rendered object against the Kubernetes schema for K8S_SCHEMA_VERSION.

    Returns None when the object validates, NO_SCHEMA when nothing can check its
    apiVersion/kind, and an error string otherwise.

    The schema is strict (`strict_schema`): it rejects fields the API does not define, which is
    the half that catches typos. A misspelled ``readinessProb`` is silently ignored by the API
    server, so the Deployment applies clean and the probe simply never runs.

    A CRD has no schema in the upstream OpenAPI spec — it lives in the cluster — so its group
    has no vendored core file, and it falls through to `crd_schema_error`.

    This is the check ``--dry-run`` performs against the live API server, done offline and
    without a cluster. Formats (``date-time`` and the like) are not asserted, matching
    kubernetes-validate, which this replaced.
    """
    api_version = doc.get("apiVersion")
    kind = doc.get("kind")
    if not isinstance(api_version, str) or not isinstance(kind, str):
        return crd_schema_error(doc)
    group, _, version = api_version.rpartition("/")
    validators = _core_validators(core_schema_file(api_version))
    validator = (validators or {}).get((group, version, kind))
    if validator is None:
        return crd_schema_error(doc)
    error = jsonschema.exceptions.best_match(
        validator.iter_errors(normalise_octal(doc))
    )
    if error is None:
        return None
    where = ".".join(str(p) for p in error.absolute_path)
    return f"{where}: {error.message}" if where else error.message
