#!/usr/bin/env python3
"""Re-download the vendored JSON schemas this repo checks rendered config against.

Three sets, refreshed together because they age the same way and are reviewed the same way:
Kubernetes' own OpenAPI v3 schemas for the core kinds ``validate/render_lib/k8s.py`` checks
manifests against, the CRD schemas it checks custom resources against, and Authelia's own
configuration schema that ``tests/services/authelia/test_authelia_config_schema.py`` checks the
rendered portal config against.

THE CRD SCHEMAS COME FROM THE CRDS THIS REPO APPLIES. Each is the ``openAPIV3Schema`` of one
version of a CustomResourceDefinition in a role's vendored upstream manifest (the
``*vendored_manifests`` pins that ``dev/vendor_manifest.py`` keeps, and flux's
``gotk-components.yaml``), with every ``description`` dropped. So the check validates against
the CRD the cluster serves at the repo's pinned Flux, Traefik, MetalLB, Longhorn and
system-upgrade-controller releases, and a release bump moves the schema in the same PR once this
script runs. A third-party catalog tracks upstream's main branch instead, ahead of some pins and
behind others. The schemas are written open, as the CRD declares them;
``validate_lib/k8s_schema.py:strict_schema`` closes them when they are loaded, as it does the
core schemas. ``test_every_vendored_crd_schema_matches_its_manifest`` fails when a manifest
moved and this script did not run.

THE CORE SCHEMAS COME FROM KUBERNETES ITSELF. They are the per-group files under
``api/openapi-spec/v3/`` in the kubernetes/kubernetes repo, at the tag ``k3s_version`` names, so
the check validates against the API the cluster actually runs, and a new minor needs nothing but
this script once k3s ships it. Each file is cut to its
``components.schemas`` with every ``description`` dropped, which takes the eight files from
5.5 MB to about 330 KB, and ``SOURCE.json`` beside them records the tag and the sha256 of each
file as upstream served it.

WHY THESE ARE VENDORED RATHER THAN FETCHED. `validate/render_lib/k8s.py` runs as a prek hook, on
every commit that touches a manifest template. A hook that resolves DNS is a hook that fails
when DNS is down — and this repo *is* the DNS: Pi-hole, unbound and the host resolver all live
here, and a session fixing a broken resolver must still be able to commit. So the schemas are a
snapshot on disk, and the network cost is paid deliberately by running this script.

WHAT AGES, AND WHAT CATCHES IT. A vendored schema drifts from the CRD the cluster actually
serves, with no signal — the failure mode this repo has a memory entry for. Two things bound it.
The `rendered-kinds-have-vendored-schemas` row of ``tests/k8s/rendered_properties/test_rendered_properties.py``
fails the moment a manifest renders a kind, core or CRD, with no schema here, so a NEW kind cannot
arrive unvalidated. And this script is idempotent: run it, and a non-empty `git diff` under
schemas/ is the drift.

Refresh: uv run python scripts/validate/refresh_vendored_schemas.py
"""

import hashlib
import json
import re
import sys
import urllib.error
import urllib.request
from collections.abc import Sequence
from pathlib import Path

from dev.vendor_manifest import pins_of, roles_in
from lib import yaml_fast
from lib.cli_help import answer_help
from lib.json_types import JsonObject, as_list, as_object
from lib.repo_paths import K8S_ROLES, SYSTEM_UPGRADE_DEFAULTS

SCHEMA_DIR = Path(__file__).resolve().parent / "schemas"
FLUX_COMPONENTS = K8S_ROLES / "flux" / "files" / "gotk-components.yaml"
KUBERNETES_OPENAPI = "https://raw.githubusercontent.com/kubernetes/kubernetes/{tag}/api/openapi-spec/v3/{name}"

# The apiVersions this repo renders, as upstream names their files. Kept in step with the tree by
# the `rendered-kinds-have-vendored-schemas` row of tests/k8s/rendered_properties/test_rendered_properties.py,
# which reads the manifests, so a manifest in a new group fails there until its group is added
# here. apiextensions.k8s.io is listed ahead of its first manifest, for the Flux
# CustomResourceDefinitions that slice D1's flux role renders
# (docs/archive/deploy/d1-flux-installed.md).
CORE_GROUP_FILES = [
    "api__v1_openapi.json",
    "apis__admissionregistration.k8s.io__v1_openapi.json",
    "apis__apiextensions.k8s.io__v1_openapi.json",
    "apis__apps__v1_openapi.json",
    "apis__batch__v1_openapi.json",
    "apis__discovery.k8s.io__v1_openapi.json",
    "apis__networking.k8s.io__v1_openapi.json",
    "apis__rbac.authorization.k8s.io__v1_openapi.json",
    "apis__scheduling.k8s.io__v1_openapi.json",
    "apis__storage.k8s.io__v1_openapi.json",
]

# (group, kind, version) for every CRD this repo renders. Kept in step with the tree by the
# `rendered-kinds-have-vendored-schemas` row of tests/k8s/rendered_properties/test_rendered_properties.py,
# which reads the manifests rather than this list — so adding a kind here without a manifest is
# harmless, and adding a manifest without a kind here fails that row.
VENDORED = [
    ("traefik.io", "ingressroute", "v1alpha1"),
    ("traefik.io", "middleware", "v1alpha1"),
    ("traefik.io", "tlsoption", "v1alpha1"),
    ("source.toolkit.fluxcd.io", "ocirepository", "v1"),
    ("kustomize.toolkit.fluxcd.io", "kustomization", "v1"),
    ("notification.toolkit.fluxcd.io", "provider", "v1beta3"),
    ("notification.toolkit.fluxcd.io", "alert", "v1beta3"),
    ("metallb.io", "ipaddresspool", "v1beta1"),
    ("metallb.io", "l2advertisement", "v1beta1"),
    ("longhorn.io", "setting", "v1beta2"),
    ("longhorn.io", "backuptarget", "v1beta2"),
    ("longhorn.io", "recurringjob", "v1beta2"),
    ("upgrade.cattle.io", "plan", "v1"),
]

# Authelia publishes a JSON Schema per MINOR release of its own configuration file, and it sets
# `additionalProperties: false` throughout — which is the property the check needs, because
# Authelia refuses to start on a key it does not recognise and nothing else between the editor
# and the SSO gate can see one.
#
# Pinned to the minor rather than tracking `latest`: `authelia_k8s_image` pins a patch release,
# and a schema from a later minor would accept keys the running binary rejects — the exact
# failure the check exists to catch, inverted.
# `test_the_vendored_schema_matches_the_pinned_image` fails when the image pin and this move
# apart, so a Renovate minor bump lands here rather than in a crashloop.
AUTHELIA_SCHEMA_MINOR = "v4.39"
AUTHELIA_SCHEMA_URL = f"https://www.authelia.com/schemas/{AUTHELIA_SCHEMA_MINOR}/json-schema/configuration.json"
AUTHELIA_SCHEMA_PATH = ("authelia.com", f"configuration_{AUTHELIA_SCHEMA_MINOR}.json")


def kubernetes_tag(k3s_defaults: str) -> str:
    """The kubernetes/kubernetes tag a k3s release is built from: v1.36.4+k3s1 -> v1.36.4.

    Reads the line as text, so a trailing comment is allowed after the version.
    """
    match = re.search(
        r"^k3s_version:\s*(v\d+\.\d+\.\d+)\+k3s\d+\s*(?:#.*)?$",
        k3s_defaults,
        re.MULTILINE,
    )
    if not match:
        raise ValueError(
            "k3s_version not found in k8s/roles/system-upgrade/defaults/main.yml"
        )
    return match.group(1)


def without_descriptions(node: object, in_properties: bool = False) -> object:
    """``node`` with every ``description`` keyword removed. A field NAMED description stays."""
    if isinstance(node, list):
        return [without_descriptions(v) for v in node]
    if not isinstance(node, dict):
        return node
    return {
        key: without_descriptions(
            value, in_properties=key == "properties" and not in_properties
        )
        for key, value in node.items()
        if in_properties or key != "description"
    }


def unresolved_refs(components: dict) -> list[str]:
    """Every ``$ref`` in ``components`` that does not name a component in the same file."""
    missing = []

    def walk(node: object) -> None:
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str) and ref.rsplit("/", 1)[-1] not in components:
                missing.append(ref)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(components)
    return missing


def vendor_core_file(body: bytes) -> bytes:
    """The vendored form of one upstream group file: its schemas only, descriptions dropped.

    Compact and in upstream's key order, so the output is a pure function of the input and a
    refresh against an unchanged tag writes identical bytes.
    """
    schemas = json.loads(body)["components"]["schemas"]
    missing = unresolved_refs(schemas)
    if missing:
        raise ValueError(f"$ref outside the file: {sorted(set(missing))[:5]}")
    vendored = {"components": {"schemas": without_descriptions(schemas)}}
    return (json.dumps(vendored, separators=(",", ":")) + "\n").encode()


def served_crd_schemas(
    manifests: Sequence[Path],
) -> dict[tuple[str, str, str], JsonObject]:
    """The ``openAPIV3Schema`` of every CRD version in ``manifests``, by (group, kind, version).

    The kind is lower-cased, as `VENDORED` and the schema file names spell it.
    """
    schemas = {}
    for path in manifests:
        for doc in yaml_fast.safe_load_all(path.read_bytes()):
            if (
                not isinstance(doc, dict)
                or doc.get("kind") != "CustomResourceDefinition"
            ):
                continue
            spec = as_object(doc["spec"], f"{path.name}: spec")
            group = str(spec["group"])
            kind = str(as_object(spec["names"], "names")["kind"]).lower()
            for version in as_list(spec["versions"], "versions"):
                version = as_object(version, "version")
                schema = as_object(version["schema"], "schema")
                schemas[(group, kind, str(version["name"]))] = as_object(
                    schema["openAPIV3Schema"], "openAPIV3Schema"
                )
    return schemas


def crd_manifests() -> list[Path]:
    """Every file in the tree that the cluster's CustomResourceDefinitions are applied from."""
    return [pin.path for role in roles_in() for pin in pins_of(role)] + [
        FLUX_COMPONENTS
    ]


def vendor_crd_schema(schema: JsonObject) -> bytes:
    """The vendored form of one CRD version's schema: descriptions dropped, indented to diff."""
    return (json.dumps(without_descriptions(schema), indent=2) + "\n").encode()


def refresh_crds() -> int:
    """Vendor the schema of every CRD kind in `VENDORED` from the repo's manifests. Returns failures."""
    served = served_crd_schemas(crd_manifests())
    failures = 0
    for group, kind, version in VENDORED:
        name = f"{group}/{kind}_{version}.json"
        schema = served.get((group, kind, version))
        if schema is None:
            print(f"  [FAIL] {name}: no vendored manifest defines it", file=sys.stderr)
            failures += 1
            continue
        vendored = vendor_crd_schema(schema)
        dest = SCHEMA_DIR / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(vendored)
        print(f"  [ok]   {name} ({len(vendored)} bytes)")
    return failures


def fetch(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=30) as resp:
        return resp.read()


def refresh_core() -> int:
    """Vendor Kubernetes' own schemas for the k3s release this repo pins. Returns failures."""
    tag = kubernetes_tag(SYSTEM_UPGRADE_DEFAULTS.read_text())
    minor = ".".join(tag.split(".")[:2])
    dest_dir = SCHEMA_DIR / "kubernetes.io" / minor
    dest_dir.mkdir(parents=True, exist_ok=True)
    sources = {}
    failures = 0
    for name in CORE_GROUP_FILES:
        try:
            body = fetch(KUBERNETES_OPENAPI.format(tag=tag, name=name))
            vendored = vendor_core_file(body)
        except (
            urllib.error.URLError,
            TimeoutError,
            OSError,
            ValueError,
            KeyError,
        ) as exc:
            print(f"  [FAIL] kubernetes.io/{minor}/{name}: {exc}", file=sys.stderr)
            failures += 1
            continue
        (dest_dir / name).write_bytes(vendored)
        sources[name] = hashlib.sha256(body).hexdigest()
        print(
            f"  [ok]   kubernetes.io/{minor}/{name} ({len(body)} -> {len(vendored)} bytes)"
        )
    if not failures:
        source = {"tag": tag, "upstream": KUBERNETES_OPENAPI, "sha256": sources}
        (dest_dir / "SOURCE.json").write_text(json.dumps(source, indent=2) + "\n")
    return failures


def refresh_authelia() -> int:
    """Vendor Authelia's configuration schema at `AUTHELIA_SCHEMA_MINOR`. Returns failures."""
    name = "/".join(AUTHELIA_SCHEMA_PATH)
    dest = SCHEMA_DIR / name
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        body = fetch(AUTHELIA_SCHEMA_URL)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        print(f"  [FAIL] {name}: {exc}", file=sys.stderr)
        return 1
    # Written as bytes, unparsed: the validator is what must be able to load it, and a
    # reformat here would make every refresh a diff even when nothing upstream changed.
    dest.write_bytes(body)
    print(f"  [ok]   {name} ({len(body)} bytes)")
    return 0


def main(argv: Sequence[str] = ()) -> int:
    """Write every vendored schema under `schemas/`.

    The core schemas and Authelia's are downloaded; the CRD schemas in `VENDORED` are read from
    the repo's vendored CRD manifests.

    Returns:
        0 if every schema was written, 1 if any failed.
    """
    # Before any download: `--help` ran a full refresh until this line, so the entry-point
    # help test rewrote the vendored schemas on every run and failed on any refused fetch.
    answer_help(__doc__, list(argv))
    SCHEMA_DIR.mkdir(exist_ok=True)
    failures = refresh_core() + refresh_crds() + refresh_authelia()
    total = len(CORE_GROUP_FILES) + len(VENDORED) + 1
    print(
        f"\n{total - failures}/{total} schema(s) refreshed into "
        f"{SCHEMA_DIR.relative_to(Path.cwd()) if SCHEMA_DIR.is_relative_to(Path.cwd()) else SCHEMA_DIR}."
        "\nA non-empty `git diff` under that directory is drift — review it as you "
        "would any dependency bump."
    )
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
