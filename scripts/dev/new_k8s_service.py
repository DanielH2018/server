#!/usr/bin/env python3
"""Scaffold a k3s service role from its name, image and port, instead of copying a sibling.

Usage::

    uv run python scripts/dev/new_k8s_service.py miniflux \\
        --image ghcr.io/miniflux/miniflux:2.2.16@sha256:<digest> --port 8080 \\
        --authelia one_factor

`--image` is refused unless it names both a tag and a digest (`repo:tag@sha256:...`): the
`every-external-image-pin-carries-a-digest` census row refuses a tag alone, and Renovate's
k8s-defaults manager cannot bump a bare `repo@sha256:...`.

A routed service sits behind Authelia at `two_factor` unless `--authelia` names another tier or
`--auth-exempt` gives the reason it serves without the gate.

The role is a `containers_list` entry plus a builder (ADR-0046). The entry is appended to
`k8s/services.yml`, and `builder.py` writes the role's manifests: its Deployment, and the
Service and routes of the entry, which the shared shapes in `scripts/renderer/builders/edge.py`
write. The role has no `tasks/` and no manifest template. Two small files sit beside the
builder:

* `defaults/main.yml` holds what has no other home: the image pin Renovate's k8s-defaults
  manager bumps, the `k8s_autodeploy` stance `lib.k8s_roles.k8s_autodeploy_denylist` raises
  without, the resources, and the pinned uid.
* `CLAUDE.md` carries the `## At a glance` markers. `scripts/docs/gen_role_glance.py`, which
  this script runs last, writes the tag, image, route, claims and stance between them, so the
  rest of the doc holds only what the generator cannot derive.

WHY A GENERATOR AND NOT A SIBLING. A copied sibling's files carry its narration, and that
narration goes stale: a Deployment can cite a Compose template that no longer exists. A role carrying someone else's history is a worse starting point than one carrying none.

WHAT IT DOES NOT WRITE, deliberately:

* No Service or route of its own. `edge.default_service` and `edge.default_ingressroutes`
  read the name, port, hostname and Authelia tier off the entry this script writes. A
  Service or route that needs more than that is a decision, so it stays a hand edit.
* No PVC, no Secret, no NetworkPolicy, no probes beyond the readiness/liveness pair on the
  service's own port. Each is a decision about the service, and a generated placeholder for a
  decision is the narration problem again in a new form.
* No deploy. Flux applies every k8s entry once the PR merges and `promote` publishes the next
  bundle, and `land.sh` follows the promotion.

The output is meant to pass `prek run --all-files` and the renderer's `cluster` render of the
new tag with no hand edits; `scripts/dev/tests/repo_tools/test_new_k8s_service.py` renders it
through the renderer's own builder path to hold that.
"""

import argparse
import json
import re
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path


from lib.cli_help import ArgumentParser

from lib.repo_paths import K8S_ROLES, K8S_SERVICES, REPO


from renderer.template_filters.authelia_access import AUTH_TIERS
from renderer.template_filters.toposort import K8S_APPLIES_LAST


STRATEGIES = ("RollingUpdate", "Recreate")

PRIORITY_CLASSES = (
    "homelab-critical",
    "homelab-standard",
    "homelab-best-effort",
)


_IMAGE_PIN = re.compile(r"[^\s@\"']+:[^\s@\"':/]+@sha256:[0-9a-f]{64}")


def image_pin(ref: str) -> str:
    """`--image`'s type: a reference carrying both a tag and a digest, returned unchanged.

    Raises:
        argparse.ArgumentTypeError: `ref` lacks the tag, the digest, or both.
    """
    if not _IMAGE_PIN.fullmatch(ref):
        raise argparse.ArgumentTypeError(
            f"{ref!r} needs a tag and a digest, as repo:tag@sha256:<64 hex>; the "
            "every-external-image-pin-carries-a-digest census refuses a tag alone"
        )
    return ref


def var_prefix(name: str) -> str:
    """The role's variable prefix: `bento-pdf` owns `bento_pdf_k8s_*`."""
    return name.replace("-", "_")


def defaults_main(
    name: str, image: str, autodeploy: bool, reason: str, uid: int
) -> str:
    prefix = var_prefix(name)
    stance = "true" if autodeploy else "false"
    return f"""---
# Renovate's k8s-defaults manager tracks this pin. Keep the tag alongside the digest
# (`repo:tag@sha256:...`): a bare `repo@sha256:...` freezes the image with no update signal.
{prefix}_k8s_image: {image}

# Renovate stance: whether an image bump here may automerge. `promote` deploys what merges.
# `lib.k8s_roles.k8s_autodeploy_denylist` raises on a role that declares neither. The reason is what makes the stance reviewable, so replace the text below
# with the property that actually decides it.
k8s_autodeploy: {stance}
k8s_autodeploy_reason: "{reason}"

{prefix}_k8s_cpu_limit: "500m"
{prefix}_k8s_mem_limit: 256Mi
{prefix}_k8s_cpu_request: "50m"
{prefix}_k8s_mem_request: 64Mi

# The uid the container runs as, pinned rather than left to the image's named user.
# `tests/k8s/workloads/test_container_security_context.py::test_every_asserting_container_pins_a_uid`
# requires it: a pod asserting runAsNonRoot with no runAsUser still passes admission after a
# tag bump moves that named user to a different uid. Read the image's own uid and set it here.
{prefix}_k8s_uid: {uid}
"""


def builder_module(name: str, strategy: str, priority_class: str, route: bool) -> str:
    """The role's `builder.py`: its Deployment, and the Service and routes of its entry."""
    prefix = var_prefix(name)
    routes = (
        '        "ingressroute.yaml": edge.default_ingressroutes(ctx),\n'
        if route
        else ""
    )
    edge_files = "the Service and routes" if route else "the Service"
    return f'''"""{name}'s manifests: its Deployment, and {edge_files} of its entry."""

from renderer.builders import edge, workload
from renderer.builders.role import Context, Manifest


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {{
        "deployment.yaml": [deployment(ctx)],
{routes}        "service.yaml": [edge.default_service(ctx)],
    }}


def deployment(ctx: Context) -> Manifest:
    port = ctx["container_item"]["port"]
    uid = ctx["{prefix}_k8s_uid"]
    root = {{"path": "/", "port": port}}
    container = {{
        "name": "{name}",
        "image": ctx["{prefix}_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "ports": [{{"containerPort": port}}],
        "securityContext": workload.hardened_security_context(non_root=True),
        "readinessProbe": {{
            "httpGet": root,
            "initialDelaySeconds": 5,
            "periodSeconds": 10,
        }},
        "livenessProbe": {{
            "httpGet": root,
            "initialDelaySeconds": 15,
            "periodSeconds": 30,
        }},
        "resources": workload.container_resources(
            cpu_limit=ctx["{prefix}_k8s_cpu_limit"],
            mem_limit=ctx["{prefix}_k8s_mem_limit"],
            cpu_request=ctx["{prefix}_k8s_cpu_request"],
            mem_request=ctx["{prefix}_k8s_mem_request"],
        ),
    }}
    return {{
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {{"name": "{name}", "namespace": ctx["k8s_namespace"]}},
        "spec": {{
            **workload.spec_shell("{strategy}"),
            "replicas": 1,
            "selector": {{"matchLabels": {{"app": "{name}"}}}},
            "template": {{
                "metadata": {{
                    "labels": {{"app": "{name}", "netpol-baseline": "enforced"}}
                }},
                "spec": {{
                    **workload.pod_shell(
                        "{priority_class}",
                        run_as_user=uid,
                        run_as_group=uid,
                        fs_group=uid,
                    ),
                    "containers": [container],
                }},
            }},
        }},
    }}
'''


def role_doc(name: str, route: bool) -> str:
    """A CLAUDE.md whose `## At a glance` block the generator fills in immediately after.

    The markers have to be present and empty: `gen_role_glance.py` writes between them and
    leaves everything else alone, so a doc without them is never filled. The block states the
    deploy tag, image, route and claims, so the prose below it states
    none of them. It keeps the one fact the block omits: the Service and the route are the
    shared shapes, written off the entry.
    """
    shared = (
        "The Service and the IngressRoute are the shared shapes "
        "`scripts/renderer/builders/edge.py:default_service` and `default_ingressroutes` "
        "write, off the containers_list entry."
        if route
        else "The Service is the shared shape "
        "`scripts/renderer/builders/edge.py:default_service` writes, off the containers_list "
        "entry. No IngressRoute: callers reach it in-cluster by Service name."
    )
    return f"""# {name} — TODO: one line on what this service is for

See repo-root `CLAUDE.md` for shared conventions.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
<!-- /generated_from -->

## Notable

- TODO: what a reader would get wrong about this role. Delete this heading if nothing does.

## Editing

- Manifests: `builder.py`. {shared}
- Image pin, Renovate stance, resources and uid: `defaults/main.yml`.
"""


def entry_lines(
    name: str,
    port: int,
    hostname: str,
    route: bool,
    auth_tier: str | None = None,
    auth_exempt: str | None = None,
) -> str:
    """The service entry, as the block this script appends to k8s/services.yml.

    Position in the list does not set the deploy order: `scripts/renderer/template_filters/toposort.py`
    derives the ordering edges from the templates and the entry, and gives each
    `K8S_APPLIES_LAST` role (netpol-baseline) an edge onto every other entry. An edge no
    template carries goes in `depends_on:` here, never in the position.

    Every entry is Flux's; it carries no `owner` key (H1.9).
    """
    lines = [f"  - name: {name}"]
    if route:
        lines.append(f'    hostname: "{hostname}"')
    lines.append(f"    port: {port}")
    if auth_exempt:
        lines.append(f"    auth_exempt: {json.dumps(auth_exempt)}")
    elif auth_tier:
        lines.append(f"    auth_tier: {auth_tier}")
    return "\n".join(lines) + "\n"


def append_entry(services: Path, entry: str) -> None:
    """Append the entry to `containers_list`, ahead of the first `K8S_APPLIES_LAST` role.

    After the LIST's last item, not the file's last line: a top-level key after
    `containers_list` would otherwise hold an entry written at the end of the file, where it
    parses as a malformed top-level mapping. Appended within the
    list rather than inserted alphabetically because the list's order does not set the deploy
    order — `scripts/renderer/template_filters/toposort.py` derives that from the entries and templates.

    A `K8S_APPLIES_LAST` entry (netpol-baseline) and the comment block above it stay after the
    new entry. The deploy applies it last wherever it sits, but
    `test_derived_order_matches_todays_hand_ordered_list` holds the list to the sorted order,
    so an entry written after it would turn that test red.

    Raises:
        ValueError: if the file declares no `containers_list`, which means the anchor this
            walk needs is gone rather than that the entry belongs at the end.
    """
    lines = services.read_text().splitlines(keepends=True)
    try:
        start = next(
            i for i, line in enumerate(lines) if line.rstrip() == "containers_list:"
        )
    except StopIteration:
        raise ValueError(f"{services} declares no containers_list") from None

    end = len(lines)
    for i in range(start + 1, len(lines)):
        if lines[i].strip() and not lines[i].startswith((" ", "\t")):
            end = i
            break
    # Blank lines before that key belong to the separation, not to the list.
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    # Ahead of the first applies-last item, and of the comment lines directly above it.
    applies_last = {f"  - name: {name}" for name in K8S_APPLIES_LAST}
    first_last = next(
        (i for i in range(start + 1, end) if lines[i].rstrip() in applies_last), None
    )
    if first_last is not None:
        end = first_last
        while end > start + 1 and lines[end - 1].startswith("  #"):
            end -= 1

    services.write_text("".join(lines[:end]) + entry + "".join(lines[end:]))


def write_role(args: argparse.Namespace, roles_dir: Path | None = None) -> list[Path]:
    """Write every file the role needs. Returns the paths written, in write order.

    Args:
        args: the parsed command line.
        roles_dir: where `<name>/` is created. Defaults to `k8s/roles`; a test passes
            a temporary directory rather than patching the module-level constant.
    """
    role = (roles_dir or K8S_ROLES) / args.name
    files = {
        role / "defaults" / "main.yml": defaults_main(
            args.name, args.image, args.autodeploy, args.autodeploy_reason, args.uid
        ),
        role / "builder.py": builder_module(
            args.name, args.strategy, args.priority_class, args.route
        ),
        role / "CLAUDE.md": role_doc(args.name, args.route),
    }
    written = []
    for path, content in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        written.append(path)
    return written


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = ArgumentParser(
        description="Scaffold a k3s service role and its containers_list entry.",
        epilog="Review the TODOs in the generated CLAUDE.md, then commit and land the PR with "
        "land.sh. Flux applies the tag once `promote` publishes the merge.",
    )
    parser.add_argument("name", help="service and role name, e.g. miniflux")
    parser.add_argument(
        "--image",
        required=True,
        type=image_pin,
        help="image reference for the pin, with its tag and digest: repo:tag@sha256:...",
    )
    parser.add_argument(
        "--port", required=True, type=int, help="the port the container listens on"
    )
    parser.add_argument(
        "--hostname",
        help="route hostname; defaults to the service name. Ignored with --no-route.",
    )
    parser.add_argument(
        "--authelia",
        choices=sorted(AUTH_TIERS),
        help="the Authelia tier of the route; two_factor when omitted. Pick two_factor for "
        "anything a stolen password alone can act on.",
    )
    parser.add_argument(
        "--auth-exempt",
        metavar="REASON",
        help="serve the route without Authelia, and record why in the entry",
    )
    parser.add_argument(
        "--no-route",
        dest="route",
        action="store_false",
        help="in-cluster only: write no IngressRoute and no hostname",
    )
    parser.add_argument(
        "--strategy",
        choices=STRATEGIES,
        default="RollingUpdate",
        help="Deployment strategy. Recreate means a downtime gap on every deploy and has to "
        "be allowlisted with a reason in tests/k8s/workloads/test_deploy_strategy.py.",
    )
    parser.add_argument(
        "--priority-class", choices=PRIORITY_CLASSES, default="homelab-best-effort"
    )
    parser.add_argument(
        "--uid",
        type=int,
        default=1000,
        help="the uid the container runs as, pinned in runAsUser/runAsGroup/fsGroup. Read it "
        "off the image rather than taking the default.",
    )
    parser.add_argument(
        "--no-autodeploy",
        dest="autodeploy",
        action="store_false",
        help="declare k8s_autodeploy: false (see --autodeploy-reason)",
    )
    parser.add_argument(
        "--autodeploy-reason",
        default="TODO: the property that decides this stance",
        help="the reason written beside k8s_autodeploy",
    )
    parser.add_argument(
        "--force", action="store_true", help="overwrite an existing role directory"
    )
    parser.add_argument(
        "--skip-glance",
        action="store_true",
        help="do not run scripts/docs/gen_role_glance.py afterwards",
    )
    args = parser.parse_args(argv)
    args.hostname = args.hostname or args.name
    if args.route and not args.auth_exempt:
        args.authelia = args.authelia or "two_factor"
    return args


def next_steps(args: argparse.Namespace, role: Path) -> str:
    """The follow-up instructions `main` prints once the role and entry are written."""
    route_census = (
        ", and ROLES_WITH_A_DEFAULT_INGRESSROUTE beside it for its route"
        if args.route
        else ""
    )
    probe_step = (
        f"Once Flux has applied `observability`, which loads {args.name}'s ingress probe, "
        f"gate it with `probe.py health {args.name}`.\n"
        if args.route
        else ""
    )
    return (
        f"\nNext: fill the TODOs in {(role / 'CLAUDE.md').relative_to(REPO)}, then\n"
        f"  prek run --all-files\n"
        f"  uv run python scripts/renderer/homelab_render.py cluster --out out --role {args.name}\n"
        f"Flux applies {args.name} once the PR merges and `promote` "
        f"publishes it: see the new-k8s-service skill.\n"
        f"{probe_step}"
        f"Secrets and NetworkPolicies are not scaffolded. A NetworkPolicy is another file "
        f"`manifests` returns in {(role / 'builder.py').relative_to(REPO)}. A Secret is a "
        f"`render_secrets` entry and a PVC a `k8s_claims` entry, both in "
        f"{(role / 'defaults' / 'main.yml').relative_to(REPO)}.\n"
        f"\nTwo censuses a new role always has to join, which `prek` does not run and CI does:\n"
        f"  BORN_FENCED_ROLES in tests/k8s/edge/test_netpol_baseline_labels.py — add "
        f"{args.name} with the sentence saying why Traefik is its only caller, or drop the "
        f"`netpol-baseline: enforced` pod label and write the role its own NetworkPolicy.\n"
        f"  ROLES_WITH_A_DEFAULT_SERVICE in "
        f"tests/k8s/workloads/test_shared_manifest_defaults.py — add {args.name}, since it "
        f"takes the shared default Service{route_census}.\n"
        f"The regen-doc-fragments prek hook rewrites the Renovate stance fragment on "
        f"your commit and fails once: stage what it wrote and commit again."
    )


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)

    role = K8S_ROLES / args.name
    if role.exists() and not args.force:
        print(
            f"error: {role.relative_to(REPO)} already exists; pass --force to overwrite",
            file=sys.stderr,
        )
        return 1
    if (args.authelia or args.auth_exempt) and not args.route:
        print(
            "error: --authelia and --auth-exempt describe a route, and --no-route writes "
            "none. Drop one of the two.",
            file=sys.stderr,
        )
        return 1
    if args.authelia and args.auth_exempt:
        print(
            "error: --auth-exempt serves the route without Authelia, so it takes no "
            "--authelia tier. Drop one of the two.",
            file=sys.stderr,
        )
        return 1

    for path in write_role(args):
        print(f"wrote {path.relative_to(REPO)}")
    append_entry(
        K8S_SERVICES,
        entry_lines(
            args.name,
            args.port,
            args.hostname,
            args.route,
            auth_tier=args.authelia,
            auth_exempt=args.auth_exempt,
        ),
    )
    print(f"appended the containers_list entry to {K8S_SERVICES.relative_to(REPO)}")

    if not args.skip_glance:
        subprocess.run(
            [sys.executable, str(REPO / "scripts" / "docs" / "gen_role_glance.py")],
            check=True,
        )

    print(next_steps(args, role))
    return 0


if __name__ == "__main__":
    sys.exit(main())
