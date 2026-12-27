"""What makes a k8s role eligible for Renovate's automerge, derived from the role sources.

The logic is what the guards agree on. A change here moves every one of them at once. The
tree-wide guards and the synthetic-role unit tests must read a role the same way, or the unit
tests stop standing for anything.

The derivation is layered, base first, and each consumer imports from the layer it needs:

  * _autodeploy.py — the roles, the denylist, the template readers, and `_auto_deployable`
  * _autodeploy_batch.py — is a Job or CronJob credited as gated
    (test_k8s_autodeploy_batch_gates.py)
  * _autodeploy_rollout.py — does each Deployment or DaemonSet declare a readinessProbe
    (test_k8s_autodeploy_rollout_gates.py)
  * _autodeploy_claims.py — PVC and claim accounting (test_k8s_autodeploy_guard.py)
"""

import re
from pathlib import Path

from lib import yaml_fast
from lib.json_types import as_object
from lib.k8s_roles import is_leftover_dir, k8s_autodeploy_denylist
from _helpers import REPO
from _k8s_render import rendered_texts

_REPO = REPO
_K8S_ROLES = _REPO / "k8s/roles"
# The role names `_roles` skips. The invariant: no role in _SHARED may pin an `_image:` var,
# because that makes a role Renovate-visible and therefore auto-deployable.
_SHARED = {"manifests"}


def _denylist() -> set[str]:
    """The denylist as `k8s_autodeploy_counts.py --denylist` prints it."""
    return set(k8s_autodeploy_denylist())


def _roles() -> list[Path]:
    """Every deployable role directory under k8s/roles/, shared roles excluded.

    `is_leftover_dir` skips `__pycache__`-only debris from a removed role. Without it these
    guards fail naming a "role" that no longer exists in git.
    """
    return sorted(
        p
        for p in _K8S_ROLES.iterdir()
        if p.is_dir() and p.name not in _SHARED and not is_leftover_dir(str(p))
    )


_RENDERED: dict[str, dict[str, str]] | None = None


def _rendered_roles() -> dict[str, dict[str, str]]:
    """Every role `_k8s_render` renders, as {role: {template name: rendered text}}."""
    global _RENDERED
    if _RENDERED is None:
        _RENDERED = {}
        for name, template, text in rendered_texts():
            _RENDERED.setdefault(name, {})[template] = text
    return _RENDERED


def _template_texts(role: Path) -> dict[str, str]:
    """`role`'s templates by name, as the deploy renders them wherever a render reaches the role.

    A role under k8s/roles/ that `_k8s_render` renders reads its render, so a workload's `kind`
    or name that moves into a role default is still seen. Two kinds of role read
    source instead, because no render reaches them: a synthetic `widget_role` tree under
    `tmp_path`, which has no inventory entry, and the caller-rendered or manifest-less roles
    `_k8s_render` skips. Every one of the latter is denylisted, and
    `test_the_render_reaches_every_auto_deployable_role` holds that, so no tree-wide guard
    judges an auto-deployable role from its source.
    """
    rendered = _rendered_roles()
    if role.parent == _K8S_ROLES and role.name in rendered:
        return rendered[role.name]
    return {t.name: t.read_text() for t in sorted((role / "templates").glob("*.j2"))}


def _deployment_templates(role: Path) -> list[str]:
    """Templates rendering a `kind: Deployment` or `kind: DaemonSet`, by name.

    Matching only Deployment would make a DaemonSet role render zero workloads and pass every
    shape guard unchecked.

    The `kind` match tolerates optional quoting (`kind: "Deployment"`) and an optional trailing
    comment (`kind: Deployment  # web`), the same tolerance `_batch_templates` already carries
    for `Job`/`CronJob`. No live template uses either spelling. The tolerance is load-bearing
    because the readiness guard judges only the templates listed here, so a quoted or
    commented `kind:` line this could not see would hide a probe-less Deployment.
    """
    return [
        name
        for name, text in sorted(_template_texts(role).items())
        if re.search(
            r"^kind:\s*[\"']?(?:Deployment|DaemonSet)[\"']?\s*(?:#.*)?$",
            text,
            re.MULTILINE,
        )
    ]


def _batch_templates(role: Path) -> list[tuple[str, str]]:
    """Every `kind: Job` or `kind: CronJob` a template renders, as (filename, metadata.name).

    A rollout check watches no Job or CronJob, so they need their own offender set. Matching only
    Deployment/DaemonSet would make a Job-only role render zero workloads and pass every shape
    guard ungated.

    A template can hold several `---`-separated YAML documents, and a batch-workload
    template holding two is not hypothetical:
    registry's `selftest-pull-job.yaml.j2`, deleted in its flip, rendered both
    `registry-selftest-pull` and `registry-selftest-pull-agent` in one file. Splitting on the document separator and
    matching `kind`/`name` within each document (rather than a single `findall` for `name:`
    over the whole file) keeps a Job's name paired with that Job, not with an unrelated
    container, volume, or a non-batch document sharing the file.

    The `kind` match tolerates an optional quoting (`kind: "Job"`) and an optional trailing
    comment (`kind: Job  # one-shot`) — both valid YAML that kubectl applies identically to
    the bare form. No template uses either spelling.
    """
    out: list[tuple[str, str]] = []
    for template, text in sorted(_template_texts(role).items()):
        for doc in re.split(r"^---\s*$", text, flags=re.MULTILINE):
            if not re.search(
                r"^kind:\s*[\"']?(?:Job|CronJob)[\"']?\s*(?:#.*)?$", doc, re.MULTILINE
            ):
                continue
            name = re.search(r"^\s{2}name:\s*(\S+)\s*$", doc, re.MULTILINE)
            out.append((template, name.group(1) if name else ""))
    return out


def _role_defaults(role: Path) -> dict:
    """`role`'s defaults/main.yml as a plain dict, or `{}` if it has none."""
    defaults = role / "defaults/main.yml"
    if not defaults.is_file():
        return {}
    return as_object(
        yaml_fast.safe_load(defaults.read_text()) or {}, "defaults/main.yml"
    )


def _auto_deployable(role: Path) -> bool:
    """Whether the role's own declaration allows auto-deploy. One that declares nothing does not."""
    return bool(_role_defaults(role).get("k8s_autodeploy"))
