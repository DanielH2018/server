"""`probe.py stray-claims` — the live PersistentVolumeClaims that no role renders.

Flux's prune never deletes a claim labelled `kustomize.toolkit.fluxcd.io/prune: disabled`, so a
retired role leaves its claim and its Longhorn volume Bound, and the backup jobs keep backing
the volume up. Step 3 of *Retiring a flux-owned service* (`docs/deploy/flux-deploy-plane.md`)
has the operator delete the claim by hand. This subcommand confirms that step happened: it
compares every live claim with the claims the render declares across every k8s tag, and names
each live claim that no role renders.

The render is the stub render `probe.py health` uses, and the live read is one
`kubectl get pvc -A`. A claim a role creates at run time instead of rendering takes an entry in
`RUNTIME_CLAIM_PREFIXES`, with the reason it is not a leftover.
"""

import argparse
from collections.abc import Iterable, Mapping

from diagnostics.probe_lib.cli_parser import Subcommand
from lib import observability
from lib.json_types import JsonObject, as_object_list
from lib.k8s_objects import K8sObject
from lib.kubectl import DEFAULT_CLUSTER, kubectl_argv, kubectl_json

PVC_KIND = "PersistentVolumeClaim"

LIST_ARGS = ("get", "pvc", "--all-namespaces", "-o", "json")

# Each claim-name prefix a role creates at run time, mapped to the reason it is not a leftover.
RUNTIME_CLAIM_PREFIXES: Mapping[str, str] = {
    "restore-drill-": "longhorn-restore-drill creates restore-drill-<pvc> for one drill and "
    "deletes it in its teardown; the drill itself reports a leftover one",
}


def claim_key(obj: K8sObject) -> str:
    """`namespace/name`, the one spelling both sides of the comparison use."""
    return f"{obj.namespace}/{obj.name}"


def stray_claims(live: Iterable[str], rendered: Iterable[str]) -> tuple[str, int]:
    """The report and exit code for `live` claims against the `rendered` ones.

    Args:
        live: Each live claim as `namespace/name`.
        rendered: Each claim the render declares, spelled the same way.

    Returns:
        The text to print and the exit code: 0 when every live claim is rendered or matches a
        `RUNTIME_CLAIM_PREFIXES` entry, 1 when one does neither.
    """
    live = frozenset(live)
    unrendered = sorted(live - frozenset(rendered))
    prefixes = tuple(RUNTIME_CLAIM_PREFIXES)
    runtime = [c for c in unrendered if c.partition("/")[2].startswith(prefixes)]
    stray = [c for c in unrendered if c not in runtime]
    lines = [
        f"{len(live)} live claims: {len(live) - len(unrendered)} rendered, "
        f"{len(runtime)} created at run time, {len(stray)} that no role renders"
    ]
    if not stray:
        return "\n".join(lines), 0
    lines.append("No role renders these claims:")
    lines += [f"  {claim}" for claim in stray]
    lines.append(
        "A retired role leaves its claim behind (docs/deploy/flux-deploy-plane.md, *Retiring "
        "a flux-owned service*, step 3). Once the data is no longer wanted, the operator "
        "deletes it with `kubectl delete pvc -n <namespace> <claim>` (operator-only). A claim "
        "a role creates at run time takes a RUNTIME_CLAIM_PREFIXES entry in "
        "scripts/diagnostics/probe_lib/stray_claims.py instead."
    )
    return "\n".join(lines), 1


def live_claims(doc: JsonObject | None) -> frozenset[str]:
    """Every live claim in `doc`, the `LIST_ARGS` read, as `namespace/name`.

    Args:
        doc: What `kubectl_json` returned for `LIST_ARGS`, None when the read failed.

    Raises:
        observability.Unreadable: kubectl failed, or listed no claim at all. An empty list
            is a broken read, not a cluster with no storage.
    """
    if doc is None:
        raise observability.Unreadable(
            "kubectl could not list the PersistentVolumeClaims"
        )
    items = as_object_list(doc.get("items"), "kubectl get pvc items")
    claims = frozenset(claim_key(K8sObject.from_item(item)) for item in items)
    if not claims:
        raise observability.Unreadable(
            "kubectl listed no PersistentVolumeClaims; an empty list is a broken read"
        )
    return claims


def rendered_claims(tags: list[str] | None = None) -> frozenset[str]:
    """Every claim the stub render of `tags` declares, as `namespace/name`.

    The renderer import is deferred, as in `health_render.rendered_docs`, so the other
    subcommands do not pay for it.

    Args:
        tags: The k8s tags to render, or None for every one.

    Raises:
        observability.Unreadable: the render declared no claim at all, which means the render
            read nothing, not that no role keeps state.
    """
    from renderer.renderer_lib.cluster import render_tag, select_tags
    from renderer.renderer_lib.documents import parse_documents
    from renderer.template_filters.secret_stubs import stub_vars

    stubs = stub_vars()
    claims = frozenset(
        claim_key(obj)
        for tag in select_tags(tags)
        for obj, _ in parse_documents(render_tag(tag, stubs).manifest_texts())
        if obj.kind == PVC_KIND
    )
    if not claims:
        raise observability.Unreadable("the render of every k8s tag declared no claim")
    return claims


def run_stray_claims(ns: argparse.Namespace) -> int:
    """Print the live claims no role renders; exit 1 when there is one."""
    if ns.dry_run:
        print(
            " ".join(kubectl_argv(*LIST_ARGS))
            + "   # compared with the render of every k8s tag"
        )
        return 0
    text, code = stray_claims(
        live_claims(kubectl_json(DEFAULT_CLUSTER, *LIST_ARGS)), rendered_claims()
    )
    print(text)
    return code


STRAY_CLAIMS = Subcommand(
    name="stray-claims",
    summary="live PersistentVolumeClaims that no role renders, such as a retired role's",
    help="live PersistentVolumeClaims that no role renders, such as one a retired role left "
    "behind. Renders every k8s tag and lists the claims with one kubectl read.",
    run=run_stray_claims,
    exits=("every live claim is rendered", "a live claim no role renders"),
)
