"""PVC and claim accounting -- which volumes a role renders, and whether it is mid-migration.

A role that renders a PVC must declare it as a claim so the snapshot and revert roles can
protect it, and a claim token that resolves through a single-variable default has to resolve
to the same literal the manifest renders. `_migrating_state` is the shape volume-snapshot exists
for: a `strategy: Recreate` Deployment against at least one rendered RWO claim.
Consumed by `test_k8s_autodeploy_guard.py`.
"""

import re
from pathlib import Path

from _autodeploy import _LITERAL_NAME, _role_defaults
from _k8s_render import rendered_role_docs
from lib.k8s_yaml import find_claim_name_refs


_PVC_KIND = re.compile(
    r"^kind:\s*[\"']?PersistentVolumeClaim[\"']?\s*(?:#.*)?$\n\s*metadata:\s*$\n",
    re.MULTILINE,
)


def _pvc_names(text: str) -> list[str]:
    """`metadata.name` for every `kind: PersistentVolumeClaim` document in `text`.

    Reads the metadata block by indentation rather than assuming `name:` is the line
    immediately after `metadata:`, so a PVC whose metadata carries `labels:` before `name:`
    still yields its claim. A key at
    the same indentation as the block's first key is a sibling of `name:`; a shallower
    indentation means the metadata block ended.

    Two limits this still does not close, both real and left as read-the-tree-by-eye cases
    rather than chased into a renderer:

    - A PVC document nested inside `{% if ... %}` is credited whether or not that condition is
      ever true.
    - A `.j2` file left in the tree after being dropped from `manifests_files` (the list
      the renderer actually applies) is credited too — this glob has no notion of
      "still deployed".

    So this predicate is not fail-closed: it is fail-open in both of those shapes, and
    fail-closed only against the metadata-ordering gap.
    """
    names = []
    for kind_match in _PVC_KIND.finditer(text):
        indent = None
        for line in text[kind_match.end() :].splitlines():
            if not line.strip():
                continue
            this_indent = len(line) - len(line.lstrip(" \t"))
            if indent is None:
                indent = this_indent
            elif this_indent < indent:
                break
            if this_indent == indent:
                name = re.match(r"name:\s*(.+?)\s*$", line.strip())
                if name:
                    names.append(name.group(1))
                    break
    return names


# A whole-field reference to exactly one role-local var.
_SINGLE_VAR_REF = re.compile(r"^\{\{\s*(\w+)\s*\}\}$")


def _resolve_claim_token(token: str, defaults: dict) -> str | None:
    """A PVC-name token, resolved to the literal claim name it renders — or None if it can't be.

    `token` is either already a literal (`_LITERAL_NAME`, this file's existing standard for "no
    Jinja left to resolve") or the single-var shape `_SINGLE_VAR_REF` matches, looked up in the
    role's OWN defaults. A var absent from defaults, a non-string value, or a value that isn't
    itself a literal (chained Jinja) all return None — the caller's job, not this function's, is
    to decide whether None means "report as unresolvable" or "count as not rendered".
    """
    token = token.strip()
    if _LITERAL_NAME.match(token):
        return token
    match = _SINGLE_VAR_REF.match(token)
    if match:
        value = defaults.get(match.group(1))
        if isinstance(value, str) and _LITERAL_NAME.match(value):
            return value
    return None


def _rendered_pvc_claims(role: Path) -> tuple[set[str], list[str]]:
    """PVC claim names `role` actually causes to exist, as `(resolved, unresolved_tokens)`.

    Two sources, because this repo builds a PVC two different ways:

    1. A `kind: PersistentVolumeClaim` document in the role's own `templates/*.j2`, such as
       the observability claims.
    2. A `name:` in the role's `k8s_claims` default, which the renderer renders from the
       `scripts/renderer/builders/role.py:claim` — the path every claim takes.

    Every token found by any path is resolved through `_resolve_claim_token`. A token that
    doesn't resolve is returned UNCHANGED in the second element rather than dropped — dropping
    it would silently pass a role whose claim var was renamed or removed out from under a live
    declaration, which is the same shape as crediting a comment, this time by omission.
    """
    defaults = _role_defaults(role)
    raw: list[str] = []

    tdir = role / "templates"
    for t in sorted(tdir.glob("*.j2")) if tdir.is_dir() else []:
        raw.extend(_pvc_names(t.read_text()))

    claims = defaults.get("k8s_claims")
    if isinstance(claims, str):
        # A Jinja expression resolves only in the renderer, so read its claims off the render.
        raw.extend(
            doc["metadata"]["name"]
            for doc in _role_docs(role)
            if doc.get("kind") == "PersistentVolumeClaim"
        )
    for claim in claims if isinstance(claims, list) else []:
        if isinstance(claim, dict) and isinstance(claim.get("name"), str):
            raw.append(claim["name"])

    resolved: set[str] = set()
    unresolved: list[str] = []
    for token in raw:
        name = _resolve_claim_token(token, defaults)
        if name is not None:
            resolved.add(name)
        else:
            unresolved.append(token)
    return resolved, unresolved


def _role_docs(role: Path) -> list[dict]:
    """The documents `role` renders, from the shared tree render.

    A builder role writes no template, so a predicate that read `templates/*.j2` would see
    nothing of it. The render covers a builder role and a template role alike.
    """
    return [doc for _role, _file, doc in rendered_role_docs(role.name)]


def _deployment_strategy_is_recreate(docs: list[dict]) -> bool:
    """Whether any Deployment among `docs` runs `strategy.type: Recreate`."""
    return any(
        doc.get("kind") == "Deployment"
        and ((doc.get("spec") or {}).get("strategy") or {}).get("type") == "Recreate"
        for doc in docs
    )


def _migrating_state(role: Path) -> bool:
    """Whether `role` has the shape volume-snapshot exists for.

    `strategy: Recreate` against at least one rendered RWO PVC claim.

    This is the mechanical definition, read off what the role actually renders — NOT off
    `k8s_autodeploy_reason` text.

    `_migrating_state` is broad on purpose: it reads `strategy: Recreate` plus a rendered RWO
    claim off every role, whether or not that role is auto-deployable. Its flagged roles overlap
    the `_auto_deployable` roles, so
    `test_auto_deployable_migrating_state_roles_declare_snapshot_pvcs` iterates a non-empty set
    and bites instead of matching an empty loop.

    Almost every PVC `_rendered_pvc_claims` can find in this repo is `ReadWriteOnce` (direct
    templates, and `role.py:claim` when a `k8s_claims` entry sets no `access_modes`), so a
    rendered claim existing at all is normally sufficient without a separate accessModes read. The
    one exception: `k8s/media-volume`'s `media-data` entry sets `access_modes: [ReadWriteMany]`. It does not corrupt this predicate
    today — `media-volume` itself renders no Recreate Deployment, so `_migrating_state` never
    reaches that claim — but a future Recreate role sharing that RWX volume would be flagged here as
    if it needed snapshot protection for a migration risk RWX doesn't actually carry the same way
    RWO does.
    """
    return _deployment_strategy_is_recreate(_role_docs(role)) and bool(
        _rendered_pvc_claims(role)[0]
    )


def _claim_name_refs(docs: list[dict]) -> set[str]:
    """Claim names the workloads among `docs` MOUNT.

    Deliberately distinct from `_rendered_pvc_claims`, which reads what a role creates. A role
    can mount a claim another role renders, and that is exactly the coupling being detected.
    Roles mounting a claim they do not own (`media-data`) are invisible to
    `_rendered_pvc_claims`; the ack key lists claim names and proves the question was asked.
    """
    return {name for doc in docs for name in find_claim_name_refs(doc)}
