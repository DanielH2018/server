"""`promote.py decide`'s object-loss check: a candidate may lose an object only on purpose.

A render that drops a NetworkPolicy, an IngressRoute, a CronJob, a Service or an RBAC object
gets it pruned while its Kustomization stays Ready, so `verify` passes. `decide` therefore
compares the objects, as `<kind>/<namespace>/<name>`, in candidate T's `cluster/` with those in
`prod`'s. T is eligible only when every object it loses is declared by a line

    Removes-Object: <kind>/<namespace>/<name>

in the message of some commit in (`prod`, T] (`lib/removes_object.py` holds the grammar). A
cluster-scoped object leaves the namespace empty, as in `ClusterRole//<name>`. A line declares
an object when the two agree with the renderer's trailing `-<digest8>` removed from each,
because the PR gate renders a built image without the registry digest `promote` pins, so one
Job's name ends differently in each render. An object whose
whole Kustomization leaves T's bundle counts like any other, because the default deletion policy
deletes it. A rename is not a removal: an object whose name, with that suffix
removed, still renders in T passes, as the soak Job and its
ConfigMap do on every revision. Nor is an object labelled or annotated
`kustomize.toolkit.fluxcd.io/prune: disabled`, which Flux's prune leaves in place (D5.1f,
*What it exempts*). The PR gate's arm 3, `scripts/validate/render_diff_gates.py`, applies the
same rules through `stem` and `prune_disabled` here.

`decide` reads `prod`'s bundle once per run and each weighed candidate's once, and skips an
ineligible candidate with the line `refusal` returns.
docs/deploy/flux-deploy-plane.md, *Removing an object on purpose*, is the operator's page.
"""

import re
from collections.abc import Iterator, Mapping

import yaml


from lib import yaml_fast
from lib.json_types import as_object

from deploy_tools.promote_lib.prune import ReadError
from renderer.renderer_lib.bundle import CLUSTER_DIR
from renderer.renderer_lib.generated_secrets import generated_secrets

# The kustomize file each bundle directory carries is not an object the cluster holds, but
# the Secrets it generates are.
_KUSTOMIZE_API = "kustomize.config.k8s.io/"
_DIGEST_SUFFIX = re.compile(r"-[0-9a-f]{8}$")
PRUNE_KEY = "kustomize.toolkit.fluxcd.io/prune"


def stem(ident: str) -> str:
    """`<kind>/<namespace>/<name>` with the name's trailing `-<digest8>` removed."""
    return _DIGEST_SUFFIX.sub("", ident)


def prune_disabled(doc: Mapping) -> bool:
    """Whether Flux's prune skips `doc`, which it does by a label or an annotation."""
    meta = doc.get("metadata") or {}
    return any(
        str((meta.get(key) or {}).get(PRUNE_KEY, "")) == "disabled"
        for key in ("labels", "annotations")
    )


def bundle_documents(files: dict[str, bytes]) -> Iterator[tuple[str, str, dict]]:
    """Each object under a bundle's `cluster/`, with its directory and its document.

    Yields:
        The object as `<kind>/<namespace>/<name>`, the `cluster/<name>/` directory holding
        it, which is the name of the Kustomization that applies it, and the parsed document.

    Raises:
        ReadError: a manifest does not parse, so the bundle cannot be compared.
    """
    for path in sorted(files):
        parts = path.split("/")
        if parts[0] != CLUSTER_DIR or len(parts) < 3 or not path.endswith(".yaml"):
            continue
        try:
            docs = list(yaml_fast.safe_load_all(files[path]))
        except yaml.YAMLError as err:
            raise ReadError(f"bundle file {path} does not parse: {err}") from err
        for doc in docs:
            if not isinstance(doc, dict):
                continue
            objects = [doc]
            if str(doc.get("apiVersion", "")).startswith(_KUSTOMIZE_API):
                objects = [secret.document() for secret in generated_secrets(doc)]
            for obj in objects:
                meta = as_object(obj.get("metadata") or {}, "metadata")
                if obj.get("kind") and meta.get("name"):
                    ident = (
                        f"{obj['kind']}/{meta.get('namespace') or ''}/{meta['name']}"
                    )
                    yield ident, parts[1], obj


def bundle_objects(files: dict[str, bytes]) -> dict[str, str]:
    """Each object under a bundle's `cluster/`, as `<kind>/<namespace>/<name>`.

    Returns:
        Each object mapped to the `cluster/<name>/` directory holding it, which is the name
        of the Kustomization that applies it.

    Raises:
        ReadError: a manifest does not parse, so the bundle cannot be compared.
    """
    return {ident: owner for ident, owner, _ in bundle_documents(files)}


def undeclared_losses(
    prod: dict[str, bytes], target: dict[str, bytes], declared: frozenset[str]
) -> list[str]:
    """The objects `prod`'s bundle holds and `target`'s lacks, that no line declares.

    An object `prune_disabled` in `prod` is exempt, as prune never deletes it, and so is one
    whose `stem` still renders in `target`. A line declares every object that shares its `stem`.

    Raises:
        ReadError: a manifest in either bundle does not parse.
    """
    held = bundle_objects(target)
    renamed = {stem(ident) for ident in held}
    declared_stems = {stem(ident) for ident in declared}
    return sorted(
        {
            ident
            for ident, _, doc in bundle_documents(prod)
            if ident not in held
            and stem(ident) not in renamed
            and not prune_disabled(doc)
            and stem(ident) not in declared_stems
        }
    )


def refusal(
    prod_bundle: dict[str, bytes],
    target_bundle: dict[str, bytes],
    declared: frozenset[str],
    prod: str,
    target: str,
) -> str:
    """The line `decide` logs when it skips `target` for a lost object, or '' when eligible.

    Raises:
        ReadError: a manifest in either bundle does not parse.
    """
    lost = undeclared_losses(prod_bundle, target_bundle, declared)
    if not lost:
        return ""
    return (
        f"promote.py: skip {target}: it loses {', '.join(lost)}, which no "
        f"Removes-Object line in ({prod}, {target}] declares"
    )
