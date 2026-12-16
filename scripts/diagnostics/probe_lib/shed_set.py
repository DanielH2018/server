"""`probe.py shed-set` — the k8s workloads to scale down when one node is lost.

Each tier in `template_filters/service_tier.py` names a service the house, SSO or the platform
needs. Everything else is the shed set: the untiered services an operator scales to zero so
the tiered ones fit on the surviving node. The set is derived from the `tier` field on
`k8s/services.yml`, through `lib.service_tiers.shed_set`, so a service joins or
leaves it by losing or gaining a `tier:` and never by an edit here.

A service is a role, not a workload, so each one is rendered and only its Deployments and
StatefulSets are printed: those are what `kubectl scale` reaches. A role that renders neither
(a DaemonSet, a CronJob, a volume or a policy set) is named on its own line as having nothing
to scale, rather than dropped. The render is `health.py`'s, the same one the deploy gate uses,
and no kubectl call is made: the set is a property of the declared tiers, not of where pods
happen to be scheduled.

It prints names rather than `kubectl scale` commands because plain kubectl is read-only here.

Flux applies every k8s service (`lib.k8s_roles.k8s_tags`), and Flux's
drift correction restores a service's rendered replicas. So for each deploy tag of a scalable
service the output also prints the suspend that must come before the scale and the resume that
comes after it, both with the field manager `homelab-operator` (D5.1b, docs/recovery/break-glass.md's
*one node is down and the survivor runs short of memory*). Both are operator-only, since they
need the k3s admin kubeconfig.
"""

import argparse
from collections.abc import Collection, Mapping, Sequence

from diagnostics.probe_lib.cli_parser import Subcommand
from diagnostics.probe_lib import core
from diagnostics.probe_lib.health import role_scalable_targets
from lib.k8s_roles import k8s_entries
from lib.render_guard import entry_tags
from lib.service_tiers import shed_set

# The hand suspend and resume of D5.1b. `homelab-operator` matches none of the managers
# kustomize-controller cleans, so the next reconcile of the root leaves the field alone.
SUSPEND_PATCH = (
    "sudo k3s kubectl -n flux-system patch kustomization {tag} --type merge "
    '--field-manager=homelab-operator -p \'{{"spec":{{"suspend":{value}}}}}\''
)


def suspend_command(tag: str, suspend: bool = True) -> str:
    """The operator's patch that suspends, or with `suspend=False` resumes, the tag `tag`."""
    return SUSPEND_PATCH.format(tag=tag, value="true" if suspend else "false")


def service_tags(entries: Mapping[str, dict]) -> dict[str, list[str]]:
    """Each service in `entries`, the service entries by name, mapped to its tags."""
    return {name: entry_tags(entry) for name, entry in entries.items()}


def format_shed_set(
    targets_by_service: Mapping[str, Collection[tuple[str, str, str]] | None],
    tags_by_service: Mapping[str, Sequence[str]] | None = None,
) -> tuple[str, int]:
    """Render `{service: [(namespace, kind, name)] or None}` as the shed list.

    `tags_by_service` maps each service to its deploy tags (`service_tags`); a service it does
    not map is its own one tag. Each tag of a scalable service gets its suspend and resume
    commands.

    Exit 2 when no service is in the set, or when none renders a scalable workload. Either
    means the read most likely missed the inventory or the renderer, not that the cluster has
    nothing to shed.
    """
    tags_by_service = tags_by_service or {}
    scalable = {svc: t for svc, t in targets_by_service.items() if t}
    if not scalable:
        return (
            "INCONCLUSIVE: no untiered k8s service rendered a Deployment or StatefulSet, so "
            "there is nothing to scale. Check that the inventory read returned "
            "k8s/services.yml's entries before believing this."
        ), 2
    lines = [
        "Scale these to zero when one node is lost, so the tiered services fit on the "
        "survivor:",
    ]
    for service, targets in scalable.items():
        for namespace, kind, name in targets:
            lines.append(f"  {service:<18} {namespace}/{kind.lower()}/{name}")
    tags = [
        tag
        for service in scalable
        for tag in sorted(tags_by_service.get(service) or [service])
    ]
    lines += [
        "",
        "Suspend each tag before scaling it, or Flux restores its replicas "
        "(operator-only, docs/recovery/break-glass.md):",
        *(f"  {suspend_command(tag)}" for tag in tags),
        "Resume each once the node is back, after reading DEPLOY_HOLD "
        "(operator-only, docs/recovery/break-glass.md step 4):",
        *(f"  {suspend_command(tag, suspend=False)}" for tag in tags),
    ]
    idle = [svc for svc, t in targets_by_service.items() if not t]
    if idle:
        lines.append("")
        lines.append(
            "Untiered, with no Deployment or StatefulSet to scale: " + ", ".join(idle)
        )
    return "\n".join(lines), 0


def run_shed_set(_ns: argparse.Namespace) -> int:
    """Print the shed set derived from the inventory's `tier` fields."""
    namespace = core.k8s_namespace()
    targets = {svc: role_scalable_targets(svc, namespace) for svc in shed_set()}
    text, code = format_shed_set(targets, service_tags(k8s_entries()))
    print(text)
    return code


SHED_SET = Subcommand(
    name="shed-set",
    summary="the untiered k8s workloads to scale down when one node is lost, derived from tier",
    help="the untiered k8s workloads to scale down when one node is lost, derived from "
    "the containers_list `tier` field (inventory only, no kubectl). Exit 2 when the set "
    "comes back empty.",
    run=run_shed_set,
)
