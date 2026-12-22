#!/usr/bin/env python3
"""Generate a single HTML page answering "what runs in this homelab".

THE PROBLEM. ~60 services are declared across two files
(k8s/services.yml and hosts/daniel-pi/vars.yml), and the only way to
answer "what runs here, on which node, behind which auth, backed up how" is to read
through 62 Ansible roles by hand. Every fact already lives in the repo — nothing
assembles them into one place, so the answer drifts out of date the moment someone
reads it instead of the current tree.

WHAT THIS DOES. Statically parses containers_list, the per-role IngressRoute macro
call and the k3s role's Longhorn backup-tier volume lists, then renders one self-contained HTML table, one row
per service. A fact this cannot derive prints "unknown" (or a more
specific reason) rather than a guess or a silently missing row: see FIELD NOTES below
for exactly which facts that is, and why.

WHY STATIC PARSING ONLY. This must never shell out to ansible or kubectl. A fresh
worktree has no Ansible collections installed (fresh-worktree-has-no-ansible-collections
in project memory), and the vars files contain SOPS-lookup and other Jinja
expressions that do not render outside a real deploy. Every value below is read with
`yaml.safe_load` and plain regex over template text — never executed.

FIELD NOTES (what is genuinely undecidable from the repo alone, and why):

  - Route domain suffix. `scripts/renderer/builders/edge.py:default_ingressroutes` builds
    the hostname as "<hostname>.local.<domain>" (and, when k8s_public_route is on and the
    entry does not set `public_route: false`, also the bare domain). A baked suffix would pick
    one tier for every reader, so the catalog writes the suffix as the literal "<domain>". On the
    docs site those placeholders become links, resolved in the browser against the URL
    the reader is on — see scripts/docs/catalog_lib/route_facts.py. WHICH names a service answers on is
    derivable and is stated outright; only the suffix is not.
  - Docker (Pi) routes. daniel-pi is the only Docker host and is LAN-only — its services
    are bound to the LAN IP directly by their own compose `ports:` list rather than routed
    through Traefik, so "route" for a docker service is a fixed LAN-direct marker, never a
    hostname.
  - Backup tier PVC claim names. A PVC's `metadata.name` is very often a Jinja var
    (`{{ foo_k8s_claim }}`) rather than a literal string. This script resolves a
    single-variable reference by grepping that role's own defaults/main.yml for a
    literal scalar; if the var lives elsewhere (group_vars, a computed expression) the
    claim name — and therefore the tier — is reported unknown rather than guessed. A
    role (home-assistant is the one found) can also mount a PVC it never declares as
    its own `kind: PersistentVolumeClaim` — the claim is provisioned elsewhere and only
    referenced by `claimName:` in a pod's volumes list; this script also scans for that
    reference, but a claim referenced with neither form (e.g. hardcoded past a
    yet-undiscovered third pattern) would still read as "no PVC (stateless)". A claim named
    by a shell variable (`${DRILL}`, in a script's own manifest) reads as no declared tier.
  - Node. Read from the role's stub-mode render and its vendored `files/upstream/` manifests.
    A role whose `files/patches/` sets placement reads unknown, because no patch is applied.
    A `kubernetes.io/hostname` nodeSelector or required node affinity pins a pod, a claim bound to a PersistentVolume with a required node
    affinity (media-volume's `media-data`) pins every pod that mounts it, a DaemonSet runs on
    every node, and a preferred node affinity only prefers. A pod constrained by any other
    node label or affinity reads unknown. A claim a node-local dynamic provisioner would bind
    at run time is not in the render, so such a claim would read as free.
  - owner. A k8s entry is not Ansible's to deploy, so its Auto-deploy cell names what applies
    it (`catalog_backup.owner_stance`): Flux through `promote`, gated by `land.sh`.

Run: uv run python scripts/docs/service_catalog.py --out /tmp/service_catalog.html
Tests: uv run pytest scripts/docs/tests/test_service_catalog.py
"""

from pathlib import Path

from docs.catalog_lib.catalog_backup import (
    backup_tier,
    claim_index,
    load_longhorn_tier_lists,
    owner_stance,
)
from docs.catalog_lib.catalog_facts import (
    auth_tier,
    k8s_route,
    local_pv_nodes,
    node_placement,
)
from docs.catalog_lib.catalog_model import K3S_DEFAULTS, K8S_ROLES, ServiceRow
from docs.catalog_lib.catalog_render import render_html, render_markdown
from lib.cli_help import ArgumentParser
from lib.estate import REPO_INVENTORY, Estate, Inventory
from lib.repo_paths import K8S_SERVICES


# Assembly


def build_rows(
    inventory: Inventory = REPO_INVENTORY,
    k8s_roles: Path = K8S_ROLES,
    k3s_defaults: Path = K3S_DEFAULTS,
) -> list[ServiceRow]:
    """Build one `ServiceRow` per k8s service.

    Args:
        inventory: The inventory: its group variables and k8s service list.
        k8s_roles: Root directory of the k8s roles.
        k3s_defaults: Path to the k3s role's `defaults/main.yml`, for the Longhorn tier lists.

    Returns:
        One `ServiceRow` per service, in `services` order.
    """
    estate = Estate(inventory)
    tiers = load_longhorn_tier_lists(
        k3s_defaults, estate.group_vars, list(estate.k8s_entries().values())
    )
    claim_classes = claim_index(k8s_roles)
    k8s_namespace = estate.group_vars.get("k8s_namespace", "homelab")
    pv_nodes = local_pv_nodes(k8s_roles / entry["name"] for entry in estate.services)

    rows: list[ServiceRow] = []
    autodeploy = f"n/a: applied by {owner_stance()}"
    for entry in estate.services:
        rows.append(
            ServiceRow(
                name=entry["name"],
                node=node_placement(k8s_roles / entry["name"], pv_nodes),
                route=k8s_route(entry, k8s_roles),
                auth_tier=auth_tier(entry),
                backup_tier=backup_tier(
                    entry,
                    k8s_namespace,
                    tiers,
                    k8s_roles,
                    claim_classes,
                ),
                autodeploy=autodeploy,
            )
        )
    return rows


def main(argv: list[str] | None = None) -> int:
    """Build the service rows and write them as HTML or Markdown, per `--format`.

    The Markdown path writes through `finish_generator` (only on a body change, for the
    committed reference page); the HTML path writes unconditionally to the artifacts dir,
    which is not committed.

    Returns:
        0 on success.
    """
    parser = ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument("--out", type=Path, required=True, help="output file path")
    parser.add_argument(
        "--format",
        choices=("html", "markdown"),
        default="html",
        help="output format (default: html, for the standalone artifact page)",
    )
    parser.add_argument(
        "--services",
        type=Path,
        default=K8S_SERVICES,
        help="override k8s/services.yml (tests)",
    )
    parser.add_argument(
        "--k8s-roles",
        type=Path,
        default=K8S_ROLES,
        help="override k8s/roles dir (tests)",
    )
    parser.add_argument(
        "--k3s-defaults",
        type=Path,
        default=K3S_DEFAULTS,
        help="override k3s defaults/main.yml",
    )
    args = parser.parse_args(argv)

    rows = build_rows(
        Inventory(services=args.services), args.k8s_roles, args.k3s_defaults
    )

    if args.format == "markdown":
        from lib.docs_provenance import finish_generator

        # Not write_text: the banner timestamp moves every run, so an unconditional write would make
        # docs-refresh commit each time.
        return finish_generator(
            "service_catalog", args.out, rows, render_markdown, "service"
        )

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(render_html(rows))
    print(f"service_catalog: wrote {len(rows)} service(s) to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
