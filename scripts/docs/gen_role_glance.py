#!/usr/bin/env python3
"""Generate the mechanical half of every role's `## At a glance` block, in place.

WHY. A role's CLAUDE.md opens with an "At a glance" block a session reads before touching the
service: the deploy tag, the image, the route, the claims. Each is declared once elsewhere — the
`containers_list` entry, `defaults/main.yml`, the templates — and a hand copy drifts the day
the source moves. This generator writes the fields that have a single reader in the tree, and a pytest gate keeps the committed block equal to what it writes.

WHAT IT WRITES, and what it leaves alone. The block sits between two HTML-comment markers
directly under the heading; everything after the closing marker is hand-written and untouched.
It carries only facts with one source each. A judgement — why a claim is on the tier it is
on, what a route bypasses, why a pin is held back — stays in the prose below the block.

DECIDED: the blocks stay, rather than moving these facts into `docs/reference/services.md`.
Re-examined 2026-09-28. Both renders share one derivation, so moving them gains no
single source of truth, and it loses locality: inject-nested-docs puts a role doc's head, this
block first, in front of a session that touches the role, and nothing injects `services.md`.

ONE FIELD SET. Every role is a k8s service role (`k8s/roles/<name>/`, every entry of
`k8s/services.yml`), and its block carries:

- an **Applied by** line (`catalog_backup.owner_stance`): it names Flux and `promote`, and says
  `land.sh --tags=<tag>` gates the rollout, the tag from `entry_tags`;
- the image REPOSITORIES and the vars that pin them (for a built image, its GHCR repository,
  the one Flux's render pulls);
- the route and its auth tier, the same derivation `docs/reference/services.md` prints, so the
  two cannot disagree;
- every PVC claim by name with its Longhorn backup tier beside it. `catalog_backup.claim_tiers`
  is the one derivation both print, so a tier is read from the claim's StorageClass and the
  k3s role's `k3s_longhorn_*_volumes` lists, never typed, and a claim named by a shell
  variable has none.

A doc with no `## At a glance` heading is refused (all of them carry it, and
`test_service_role_claude_md_has_at_a_glance.py` requires it).

THE IMAGE LINE NAMES THE REPOSITORY, NEVER THE TAG OR DIGEST. Renovate automerges a
non-major or digest bump to an eligible role's `_image:` pin (`renovate.json`, the
`k8s image` rules), and it edits `defaults/main.yml` alone. A generated line carrying the
resolved pin would fall stale on exactly those PRs, and the gate would turn every one of
them red — an automerge path traded for a doc field. The repository moves only in a
deliberate PR, where regenerating is one command. The tag is one `grep` away in the var
the line names.

RUN AT COMMIT TIME, NOT BY THE DOCS-REFRESH CRON. The `regen-role-glance` prek hook runs
`--fix` on every commit that touches a source this generator reads. It rewrites a
stale block and exits 1 like a formatter, so the author stages the rewritten doc and commits
again. The block therefore lands in the same commit as the change that moved it, with no
hand step. The cron stages `docs/reference` and `docs/assets/generated` only, and a write
under `k8s/roles/` would leave the primary checkout dirty, which parks
`homelab-checkout-sync`. `scripts/docs/tests/test_gen_role_glance.py` stays as the CI backstop for a
commit that skipped prek.

DECIDED: the hook regenerates at commit time rather than `inject-nested-docs` generating
the block when a doc is read. The harness loads a role doc natively on Read, Edit
and Write, and the hook skips any doc the harness already loaded, so a block that exists
only at injection time is absent from most sessions. It would also be absent on GitHub, in
an editor, on the MkDocs site and in a PR diff, where a reviewer sees a route or claim move.

STATIC PARSING ONLY, like every generator here: role defaults through `yaml.safe_load`,
templates through regexes, nothing imported to evaluate. The one renderer module it
reads, `renderer_lib/task_inputs.py`, reads the image builds from a role's defaults and
evaluates nothing.

Usage::

    uv run python scripts/docs/gen_role_glance.py          # write every stale block
    uv run python scripts/docs/gen_role_glance.py --check  # list stale docs, write nothing
    uv run python scripts/docs/gen_role_glance.py --fix    # write, exit 1 if any was stale
"""

import ast
import textwrap
from collections.abc import Callable
from functools import cache
import re

from pathlib import Path
from typing import Any

from docs.catalog_lib.catalog_backup import (
    LonghornTiers,
    claim_index,
    claim_tiers,
    load_longhorn_tier_lists,
    owner_stance,
)
from docs.catalog_lib.catalog_facts import auth_tier, k8s_route
from docs.catalog_lib.catalog_model import K3S_DEFAULTS, K8S_ROLES
from docs.catalog_lib.route_facts import NO_PAGE
from lib.cli_help import ArgumentParser
from lib.estate import Estate, role_defaults
from lib.render_guard import entry_tags
from lib.repo_paths import REPO, builder_files, has_builder

SELF = "scripts/docs/gen_role_glance.py"
HEADING = "## At a glance"
SHARED_BUILDERS = REPO / "scripts" / "renderer" / "builders"
# `generated_from:` is the literal the repo's other generated content carries; a reader
# who greps for it finds every generated region at once. The marker names what moves the
# block.
BEGIN_PREFIX = f"<!-- generated_from: {SELF} -- "


def begin_marker(sources: str) -> str:
    return (
        f"{BEGIN_PREFIX}do not edit between this line and the closing marker. "
        f"Regenerate with `uv run python {SELF}` after changing this role's {sources}. -->"
    )


BEGIN = begin_marker(
    "defaults, templates or containers_list entry, or the Longhorn tier lists in "
    "k8s/roles/longhorn-reconcile/defaults/main.yml"
)
END = "<!-- /generated_from -->"
# Repeated from `renderer_lib/images.py`: importing it would pull the renderer into this hook's
# `files` closure; a test holds them equal.
GHCR = "ghcr.io/danielh2018"
WIDTH = 95


class MissingHeading(ValueError):
    """The doc has no `## At a glance` heading to put the block under."""


_DIGEST_RE = re.compile(r"@sha256:[0-9a-f]+$")


def image_repository(ref: str) -> str:
    """`lscr.io/linuxserver/sonarr:4.0.19@sha256:…` -> `lscr.io/linuxserver/sonarr`."""
    ref = _DIGEST_RE.sub("", ref.strip())
    head, sep, tail = ref.rpartition(":")
    # A `:` after the last `/` is a tag; before it, a registry port.
    if sep and "/" not in tail:
        return head
    return ref


@cache
def shared_builder_images() -> dict[str, set[str]]:
    """Each shared builder function, as `module.function`, and the `*_image` keys it reads.

    A function's keys include those of the functions of its own module that it names.
    """
    reads = {}
    for path in sorted(SHARED_BUILDERS.glob("*.py")):
        words = {
            node.name: set(re.findall(r"\w+", ast.unparse(node)))
            for node in ast.parse(path.read_text()).body
            if isinstance(node, ast.FunctionDef)
        }
        for name in words:
            called, new = set(), {name}
            while new:
                called |= new
                new = {w for f in new for w in words[f]} & words.keys() - called
            keys = {w for f in called for w in words[f] if w.endswith("_image")}
            reads[f"{path.stem}.{name}"] = keys
    return reads


def image_vars(
    role_dir: Path, defaults: dict[str, Any], group_vars: dict[str, Any]
) -> list[tuple[str, str]]:
    """`(var, ref)` for every `*_image` the role runs, in the role's defaults then group_vars.

    A group_vars pin counts when the role's own builder, a template of it or a shared builder
    function it calls names the variable.
    """
    files = [*builder_files(role_dir), *sorted(role_dir.glob("templates/**/*.j2"))]
    source = "\n".join(p.read_text() for p in files)
    named = set(re.findall(r"\w+_image\b", source))
    for function in set(re.findall(r"\b\w+\.\w+(?=\()", source)):
        named |= shared_builder_images().get(function, set())
    return [
        (str(k), str(v))
        for layer, names in ((defaults, defaults.keys()), (group_vars, named))
        for k, v in layer.items()
        if k in names and str(k).endswith("_image") and isinstance(v, str)
    ]


def built_images(defaults: dict[str, Any]) -> list[str]:
    """The name of each image the role builds, in the order its defaults list them."""
    return [
        str(build["image_builder_name"])
        for build in defaults.get("image_builder_builds") or []
    ]


def glance_lines(
    entry: dict[str, Any],
    role_dir: Path,
    *,
    group_vars: dict[str, Any],
    k8s_roles: Path = K8S_ROLES,
    k3s_defaults: Path = K3S_DEFAULTS,
    claim_classes: dict[str, str | None] | None = None,
    tiers: LonghornTiers | None = None,
) -> list[str]:
    """The block's bullet lines for one deployed k8s role, unwrapped.

    `claim_classes` is `claim_index(k8s_roles)` and `tiers` the Longhorn tier lists, both
    built once by the caller that renders every role; built here for a single-role call,
    whose tier lists derive the R2 set from the repo's service list.
    """
    name = entry["name"]
    defaults = role_defaults(role_dir)
    tags = ",".join(entry_tags(entry))
    lines = [f"- **Applied by:** {owner_stance(tags)}"]

    images = [f"`{GHCR}/{built}` (built here)" for built in built_images(defaults)]
    images += [
        f"`{GHCR}/{built}` (built by {owner})"
        for owner in defaults.get("image_builder_uses") or []
        for built in built_images(role_defaults(k8s_roles / owner))
    ]
    images += [
        f"`{image_repository(ref)}` (`{var}`)"
        for var, ref in image_vars(role_dir, defaults, group_vars)
    ]
    if images:
        label = "Image" if len(images) == 1 else "Images"
        lines.append(f"- **{label}:** {', '.join(images)}")

    route = k8s_route(entry, k8s_roles)
    if route.startswith("no route"):
        writer = "its builder writes" if has_builder(role_dir) else "the role renders"
        lines.append(f"- **Route:** none ({writer} no `ingressroute.yaml`)")
    else:
        route, lan_only = (
            route.removesuffix(" (LAN only)"),
            route.endswith(" (LAN only)"),
        )
        page = route != NO_PAGE
        if not page:
            # A glance is not linkified, and a caller of the API still needs its name.
            route = f"{entry.get('hostname') or name}.local.<domain>"
        hosts = " · ".join(f"`{h.strip()}`" for h in route.split("·"))
        reach = ", ".join(
            ([] if page else [NO_PAGE]) + (["LAN only"] if lan_only else [])
        )
        reach = f" ({reach})" if reach else ""
        # The catalogue's "none (public/no-auth)" reads wrong beside "(LAN only)".
        auth = auth_tier(entry).replace("none (public/no-auth)", "no Authelia")
        lines.append(f"- **Route:** {hosts}{reach}, {auth}")

    claims = claim_tiers(
        role_dir,
        k8s_namespace=group_vars.get("k8s_namespace", "homelab"),
        tiers=tiers or load_longhorn_tier_lists(k3s_defaults, group_vars),
        k8s_roles=k8s_roles,
        claim_classes=claim_classes,
    )
    if claims:
        # A claim named by a template loop variable cannot be named by the parser; say so rather
        # than print the expression.
        named = [(c, tier) for c, tier in claims if "{{" not in c]
        looped = [c for c, _ in claims if "{{" in c]
        cells = ", ".join(f"`{claim}` ({tier})" for claim, tier in named)
        if looped:
            exprs = ", ".join(f"`{expr}`" for expr in looped)
            cells += (
                ", plus " if named else ""
            ) + f"the claims a template loop declares ({exprs})"
        label = "Claim" if len(claims) == 1 and not looped else "Claims"
        lines.append(f"- **{label}:** {cells}")
    else:
        lines.append("- **Claims:** none (no PVC)")

    return lines


def render_block(lines: list[str], begin: str = BEGIN) -> str:
    """The markers around the bullets, each bullet wrapped the way the prose beside it is."""
    wrapped = [
        textwrap.fill(
            line,
            width=WIDTH,
            # A sub-bullet hangs two spaces past its own indent, like the top-level ones.
            subsequent_indent=" " * (len(line) - len(line.lstrip(" ")) + 2),
            break_long_words=False,
            break_on_hyphens=False,
        )
        for line in lines
    ]
    return "\n".join([begin, *wrapped, END]) + "\n"


def render_doc(text: str, block: str) -> str:
    """`text` with `block` as the first thing under the heading, replacing an older block.

    Only the region between the markers is generated. A doc that has the heading but no
    markers yet gets the block inserted directly under the heading, above whatever bullets
    were there — nothing hand-written is removed by this function, ever. A doc with no
    heading is refused.
    """
    lines = text.split("\n")
    try:
        at = next(i for i, line in enumerate(lines) if line.rstrip() == HEADING)
    except StopIteration:
        raise MissingHeading(f"no `{HEADING}` heading") from None
    head = lines[: at + 1]
    rest = lines[at + 1 :]
    if rest and rest[0].startswith(BEGIN_PREFIX):
        try:
            close = next(i for i, line in enumerate(rest) if line.rstrip() == END)
        except StopIteration:
            raise ValueError(
                f"opening marker under `{HEADING}` has no `{END}`"
            ) from None
        rest = rest[close + 1 :]
    # One blank line between the block and the hand-written bullets, however the file had it.
    while rest and rest[0].strip() == "":
        rest.pop(0)
    return "\n".join(head) + "\n" + block + "\n" + "\n".join(rest)


def _refresh(doc: Path, block: str, *, write: bool) -> bool:
    """True when `doc`'s committed block differs from `block`; rewrites the doc if asked."""
    text = doc.read_text() if doc.is_file() else ""
    try:
        fresh = render_doc(text, block)
    except MissingHeading as exc:
        raise MissingHeading(
            f"{doc.relative_to(REPO) if doc.is_relative_to(REPO) else doc}: {exc}"
        ) from None
    if fresh == text:
        return False
    if write:
        doc.write_text(fresh)
    return True


def stale_k8s_docs(
    *,
    write: bool,
    estate: Estate | None = None,
    k8s_roles: Path = K8S_ROLES,
    k3s_defaults: Path = K3S_DEFAULTS,
) -> list[str]:
    """`k8s/<name>` for every deployed k8s role whose block differs from a fresh render.

    Raises `MissingHeading` naming the role for a deployed role whose doc has no heading.
    """
    estate = estate or Estate()
    group_vars = estate.group_vars
    claim_classes = claim_index(k8s_roles)
    entries = estate.k8s_entries()
    tiers = load_longhorn_tier_lists(k3s_defaults, group_vars, list(entries.values()))
    stale: list[str] = []
    for entry in entries.values():
        name = entry["name"]
        role_dir = k8s_roles / name
        block = render_block(
            glance_lines(
                entry,
                role_dir,
                group_vars=group_vars,
                k8s_roles=k8s_roles,
                k3s_defaults=k3s_defaults,
                claim_classes=claim_classes,
                tiers=tiers,
            )
        )
        if _refresh(role_dir / "CLAUDE.md", block, write=write):
            stale.append(f"k8s/{name}")
    return stale


def stale_docs(*, write: bool) -> list[str]:
    """Every plane's stale docs, `<plane>/<role>`; writes them if asked."""
    estate = Estate()
    return stale_k8s_docs(write=write, estate=estate)


def report(stale: list[str], *, check: bool, fix: bool) -> int:
    """Print the outcome of a run over `stale` and return the exit code.

    `--check` and `--fix` both exit 1 when a doc was stale: `--check` wrote nothing, and
    `--fix` wrote the docs and fails like a formatter so the commit stops for a re-stage.
    A plain run always exits 0.
    """
    if check:
        if stale:
            print(f"gen_role_glance: stale At a glance block in: {', '.join(stale)}")
            print(f"  regenerate with: uv run python {SELF}")
            return 1
        print("gen_role_glance: every At a glance block matches the tree")
        return 0
    if fix and stale:
        print(f"gen_role_glance: rewrote the At a glance block in: {', '.join(stale)}")
        print("  stage the rewritten docs and commit again")
        return 1
    print(f"gen_role_glance: {len(stale)} doc(s) written")
    return 0


def main(
    argv: list[str] | None = None,
    *,
    find_stale: Callable[..., list[str]] = stale_docs,
) -> int:
    """Run the CLI over `find_stale`, which takes `write=` and returns the stale docs.

    `find_stale` is the seam a test uses to point a real run at fixture roles.
    """
    parser = ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--check",
        action="store_true",
        help="exit 1 naming every stale doc; write nothing",
    )
    mode.add_argument(
        "--fix",
        action="store_true",
        help="write every stale doc, then exit 1 naming them (the prek hook's mode)",
    )
    args = parser.parse_args(argv)
    stale = find_stale(write=not args.check)
    return report(stale, check=args.check, fix=args.fix)


if __name__ == "__main__":
    raise SystemExit(main())
