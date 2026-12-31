"""The k8s family of `render_templates.py`: every file the renderer writes for a k8s tag.

The files are ``render_tag``'s in stub mode, so what this checks is what Flux applies, with a
stub in place of each secret. Structural check only: no SOPS access is needed.

Every parsed object is then validated against the Kubernetes OpenAPI schema for
``K8S_SCHEMA_VERSION``, vendored from Kubernetes itself and made strict, so an undefined field is
an error. That is the check ``--dry-run`` makes against the live API server, made offline
instead: no cluster, and on a PR. A CRD is checked against the schema vendored from its
CustomResourceDefinition, made strict the same way, and one with neither is reported as skipped
rather than passed.

Each ValidatingAdmissionPolicy's CEL is type-checked against the same core schemas
(``validate_lib/policy_cel_types.py``). A ``--dry-run=server`` create types ``object`` as
``dyn``, so it passes a comparison such as ``object.spec.replicas == "3"`` that the API server's
type-checking controller later flags and admission then refuses.

Each shell script a ConfigMap carries gets ``bash -n`` and shellcheck, because its source may
be a ``.sh.j2``, which the shellcheck hook does not read.

Also cross-checks every ``persistentVolumeClaim.claimName`` against the PVC names actually
rendered across the whole tree (a Deployment mounting a PVC nothing declares passes admission —
PVC binding is a scheduling concern, not a validating webhook — so this is otherwise only caught
live). Reported as ``[WARN]``, not folded into the failure count. Promote to a hard failure (fold
`unresolved` into `failures` in run()) once it has run clean — no false positive — for a while.

The parsing pieces live under ``scripts/lib/`` — ``k8s_roles`` (which roles are rendered and
which are exempt) and ``k8s_yaml`` (the strict loaders and the claim names). The two rule
modules only this family imports sit in ``validate_lib/``: ``k8s_schema`` (the OpenAPI and
vendored-CRD checks) and ``k8s_net_rules`` (the two semantic rules no schema can make).
"""

import sys
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from lib.k8s_roles import (
    SKIP_ROLES,
    k8s_entries,
    non_manifest_documents,
    role_dirs,
)
from lib.k8s_yaml import (
    find_claim_name_refs,
    find_pvc_names,
    parse_docs,
    yaml_error,
)
from lib.render_guard import dump_numbered
from lib.repo_paths import K8S_ROLES, K8S_SERVICES, has_builder
from validate.validate_lib.k8s_net_rules import (
    https_route_without_tls,
    netpol_port_mismatches,
    service_port_translations,
    workload_container_ports,
)
from validate.validate_lib.k8s_schema import K8S_SCHEMA_VERSION, NO_SCHEMA, schema_error
from validate.validate_lib.shell_lint import is_shell, shell_errors
from validate.validate_lib.policy_cel_types import policy_type_errors

if TYPE_CHECKING:
    from renderer.renderer_lib.cluster import RenderedTag


def role_names(k8s_roles: Path) -> list[str]:
    """Every role under `k8s_roles` this validator renders, sorted: all but `SKIP_ROLES`."""
    return [d.name for d in role_dirs(k8s_roles, exclude=SKIP_ROLES)]


def _manifests(rendered: "RenderedTag") -> list[tuple[str, str]]:
    """Each file a `RenderedTag` holds, by name, less the `kustomization.yaml` of each directory."""
    from renderer.renderer_lib.bundle import KUSTOMIZATION

    return [
        (name, text)
        for files in rendered.directories().values()
        for name, text in files.items()
        if name != KUSTOMIZATION
    ]


def _config_map_scripts(rel: str, docs: list) -> dict[str, bytes]:
    """Each shell script the ConfigMaps in `docs` carry, named by file and key."""
    return {
        f"{rel}: {key}": value.encode()
        for doc in docs
        if isinstance(doc, dict) and doc.get("kind") == "ConfigMap"
        for key, value in (doc.get("data") or {}).items()
        if isinstance(value, str) and is_shell(value.encode())
    }


def run(ok: Callable[[str], None], render: Callable | None = None) -> tuple[int, int]:
    """Validate what the renderer writes for every k8s role against the k3s schemas.

    Reads each tag's stub-mode `render_tag` output, the bytes Flux would apply with a stub for
    each secret. Checks each file is valid, duplicate-key-free YAML, schema-checks each object
    against `K8S_SCHEMA_VERSION` (or its vendored CRD), and cross-references every declared
    PersistentVolumeClaim against every `claimName` reference across all roles.

    Args:
        ok: Prints the `[ok]` line of each clean file.
        render: Takes a tag and its stubs and returns its `RenderedTag`. The default is
            `render_tag`; a test passes one that writes a file the validator must reject.

    Returns:
        (files checked, failures). A failure is a file that did not render, parse or
        schema-check clean, or a ConfigMap script a linter flags.
    """
    from renderer.renderer_lib.cluster import RenderError, render_tag
    from renderer.shadow_diff import stub_vars

    entries = k8s_entries()
    stubs = stub_vars()
    render = render or render_tag

    roles = role_names(K8S_ROLES)
    checked = failures = 0
    # The claimName cross-reference runs once after the loop: a reference in role A can name a PVC
    # role B declares.
    pvc_names: set[str] = set()
    parsed_templates: list[tuple[str, list]] = []
    for role in roles:
        if not has_builder(K8S_ROLES / role):
            # A role that only delegates to image-builder owns no manifests; it still needs an
            # inventory entry, so the check below is not skipped.
            if role in entries:
                continue
            print(f"  [FAIL] {role}: no builder found", file=sys.stderr)
            failures += 1
            continue
        # A k8s role with no inventory entry would render every port and hostname as STUB and
        # quietly pass.
        if role not in entries:
            print(
                f"  [FAIL] {role}: no entry in {K8S_SERVICES.name}",
                file=sys.stderr,
            )
            failures += 1
            continue

        try:
            rendered = render(role, stubs)
        except RenderError as exc:
            failures += 1
            print(f"  [FAIL] {role}: {exc}", file=sys.stderr)
            continue
        for name, text in _manifests(rendered):
            checked += 1
            rel = f"{role}/{name}"
            err = yaml_error(text)
            if err:
                print(f"\n----- rendered {rel} -----", file=sys.stderr)
                dump_numbered(text)
                failures += 1
                print(f"  [FAIL] {rel}: {err}", file=sys.stderr)
                continue
            docs = parse_docs(text)
            kindless = non_manifest_documents(docs)
            if kindless:
                # A document with no `kind` is not a manifest, and nothing downstream would look at
                # it.
                failures += 1
                print(
                    f"  [FAIL] {rel}: renders {len(kindless)} document(s) with no `kind` — "
                    "not a Kubernetes manifest; app config belongs in a payload template",
                    file=sys.stderr,
                )
                continue
            for doc in docs:
                pvc_names.update(find_pvc_names(doc))
            parsed_templates.append((rel, docs))
            ok(f"  [ok]   {rel}")

    # WARNING ONLY, deliberately: a false positive must not block a deploy. This proves only that
    # the referenced NAME exists in what got rendered; PVC binding is a scheduling concern.
    unresolved = 0
    for rel, docs in parsed_templates:
        for doc in docs:
            for claim in find_claim_name_refs(doc):
                if claim not in pvc_names:
                    unresolved += 1
                    print(
                        f"  [WARN] {rel}: claimName {claim!r} matches no rendered "
                        "PersistentVolumeClaim",
                        file=sys.stderr,
                    )
    if unresolved:
        print(
            f"\n{unresolved} claimName reference(s) match no rendered PVC — WARNING ONLY, does "
            "not fail the build. A brand-new service naming a PVC that doesn't exist yet would "
            "show up here.",
            file=sys.stderr,
        )

    # IngressRoute is a CRD, so `schema_error` skips it, and a NetworkPolicy port passes any schema
    # whatever number it holds; both apply cleanly and then match nothing.
    for rel, docs in parsed_templates:
        for doc in docs:
            if not isinstance(doc, dict):
                continue
            err = https_route_without_tls(doc)
            if err:
                failures += 1
                print(f"  [FAIL] {rel}: {err}", file=sys.stderr)

    # WARNING ONLY, as the claimName check: a false positive on the network plane must not block a
    # deploy.
    all_docs = [
        doc for _, docs in parsed_templates for doc in docs if isinstance(doc, dict)
    ]
    by_labels = workload_container_ports(all_docs)
    translations = service_port_translations(all_docs)
    for rel, docs in parsed_templates:
        for doc in docs:
            if not isinstance(doc, dict):
                continue
            for problem in netpol_port_mismatches(doc, by_labels, translations):
                print(f"  [WARN] {rel}: {problem}", file=sys.stderr)

    # A hard failure: an error here is what `kubectl apply --dry-run=server` would reject, leaving
    # an apply half done.
    schema_failures = 0
    skipped_kinds: dict[str, int] = {}
    for rel, docs in parsed_templates:
        for doc in docs:
            if not isinstance(doc, dict) or "kind" not in doc:
                continue
            err = schema_error(doc)
            if err is NO_SCHEMA:
                kind = f"{doc.get('apiVersion')}/{doc.get('kind')}"
                skipped_kinds[kind] = skipped_kinds.get(kind, 0) + 1
            elif err:
                schema_failures += 1
                print(
                    f"  [FAIL] {rel}: {doc.get('kind')} fails the "
                    f"v{K8S_SCHEMA_VERSION} schema — {err}",
                    file=sys.stderr,
                )
    failures += schema_failures

    for rel, docs in parsed_templates:
        for doc in docs:
            if not isinstance(doc, dict):
                continue
            for problem in policy_type_errors(doc):
                failures += 1
                print(
                    f"  [FAIL] {rel}: ValidatingAdmissionPolicy "
                    f"{doc.get('metadata', {}).get('name')} {problem}",
                    file=sys.stderr,
                )

    scripts: dict[str, bytes] = {}
    for rel, docs in parsed_templates:
        scripts |= _config_map_scripts(rel, docs)
    for name, err in shell_errors(scripts).items():
        failures += 1
        print(f"  [FAIL] {name}: {err}", file=sys.stderr)

    # Printed rather than silent: an unschema'd kind is unvalidated. This should read 0; a CRD kind
    # here means no vendored CRD defines it, which tests/k8s/rendered_properties/test_rendered_properties.py fails
    # on.
    if skipped_kinds:
        total = sum(skipped_kinds.values())
        detail = ", ".join(f"{k} x{v}" for k, v in sorted(skipped_kinds.items()))
        print(
            f"\n{total} object(s) matched neither the v{K8S_SCHEMA_VERSION} core schema nor a "
            f"vendored CRD, and were NOT schema-checked: {detail}\n"
            "Add a core group to CORE_GROUP_FILES in scripts/validate/refresh_vendored_schemas.py, "
            "or vendor the CRD's manifest with scripts/dev/vendor_manifest.py."
        )

    return checked, failures
