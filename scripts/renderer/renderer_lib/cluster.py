"""Render k8s roles into C1's cluster layout: `DIR/cluster/<tag>/` and its `kustomization.yaml`.

Each tag renders with the context from `renderer_lib.context`, through the repo's Jinja environment and a strict undefined. A
name no layer supplies stops the render, where the render guards' `StubUndefined` would print
`STUB` into the output.

The file rules:

- The file list comes from `resolved_manifest_files`, or from the role's own
  `manifests_files` where it sets one.
- A role with a `builder.py` takes those files from its builder instead
  (`renderer.builders.role`), which also writes its claims, declared Secrets and Jobs.
- A basename the role ships no template for renders from the shared default in
  `k8s/templates/`, `service.yaml` and `ingressroute.yaml`.
- Each `k8s_claims` entry renders `claim-default.yaml.j2` to `claim-<name>.yaml`.
- Each `render_secrets` entry renders `secret-default.yaml.j2` to `secret-<name>.yaml`.
- A prune-armed role renders every one of those through `role-labelled.yaml.j2`, which stamps
  `homelab/role` on each document.
- `manifests_deferred_files` render from the role's own templates, or come from its builder,
  unlabelled, into `DIR/cluster/<tag>-deferred/`.

One rule is the renderer's alone: a role's `templates/verify/*.yaml.j2` (`verify_files`) render
unlabelled into `DIR/cluster/<tag>-verify/`, the verify and post-apply mutation Jobs Flux runs
once the tag is applied (D5.1a1). Its `templates/precheck/*.yaml.j2` render
the same way into `DIR/cluster/<tag>-precheck/`, the check Jobs the tag waits on.
Ansible never reads either directory. Those templates also see `flux_job_image`, the image
every such Job runs, `flux_job_connect`, the text of the helper a Job script that dials a
Service carries beside it, and `flux_job_parse`, the text of the parser a Job script that reads
an EndpointSlice or a Prometheus answer carries beside it, and `flux_job_verify`, the text of
the control and isolation legs a NetworkPolicy verify script carries beside it.

A role's vendored files are no template, and `attach_vendored` adds them to `DIR/cluster/<tag>/`
byte for byte after every pass that edits rendered text (H1.1a). `rendered_docs()` holds none
of them, so the fleet guards, except the per-container resources guard, never read them; H1's
*Vendored upstream manifests* names the guards that bypasses and why it is accepted.

A value a role task computes, such as a content tag or a script checksum, comes from
`task_inputs.derived_facts` and goes in as a `set_fact` would, over every file layer.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

import jinja2

from renderer.renderer_lib.targets import render_targets, vendored_paths
from lib import yaml_fast
from lib.json_types import as_object
from lib.guard_jinja_env import ansible_bool
from lib.estate import REPO_INVENTORY, Inventory, shared_vars
from lib.k8s_roles import (
    CLAIM_TEMPLATE,
    MANIFESTS_PRUNE_DEFAULT,
    SECRET_TEMPLATE,
    SHARED_MANIFEST_DEFAULTS,
    declared_secret_file,
    k8s_tags,
    resolved_manifest_files,
    role_defaults,
)
from lib.render_guard import SHARED_TPL, k8s_services
from lib.repo_paths import JOB_FILES, K8S_ROLES, K8S_SERVICES, has_builder
from lib.tag_kinds import DEFERRED, PRECHECK, TAG_KINDS, VERIFY, TagKind
from renderer.renderer_lib.bundle import (
    KUSTOMIZATION,
    SHARED_KINDS,
    kustomization_text,
    reserved_tags,
)
from renderer.builders import role as builder
from renderer.renderer_lib.context import template_context
from renderer.renderer_lib.environment import (
    RenderError,
    loader_name,
    render_file,
    renderer_env,
)
from renderer.renderer_lib.key_models import key_errors, keys_model
from renderer.renderer_lib.ordering import Ordering, ships_jobs, verify_files
from renderer.renderer_lib.suspension import SYNC_SUSPEND_KEY, sync_suspend_refusal
from renderer.renderer_lib.task_inputs import derived_facts, render_defaults


from renderer.template_filters.toposort import K8S_APPLIES_LAST, build_k8s_dep_map

LABEL_WRAPPER = SHARED_TPL / "role-labelled.yaml.j2"
FLUX_DEFAULTS = K8S_ROLES / "flux" / "defaults" / "main.yml"
FLUX_JOB_CONNECT = JOB_FILES / "flux_job_connect.py"
FLUX_JOB_PARSE = JOB_FILES / "flux_job_parse.py"
FLUX_JOB_VERIFY = JOB_FILES / "flux_job_verify.py"
# Each group variable naming a namespace that a role creates, mapped to that role. A deferred
# document in that namespace gives `<tag>-deferred` an edge to the role (D4.2).
NAMESPACE_ROLE_VARS = {"k8s_observability_namespace": "observability"}
# The render keys that decide what the manifests role renders and where.
INCLUDE_KEYS = frozenset(
    {
        "manifests_files",
        "manifests_deferred_files",
        "manifests_deferred_dir_name",
        "manifests_prune",
    }
)


class RenderRefused(ValueError):
    """A requested render that the renderer will not start; nothing has been written."""


@dataclass(frozen=True)
class RenderedTag:
    """One tag's rendered directories.

    Attributes:
        tag: The deploy tag, and the directory's name under `DIR/cluster/`.
        files: Each file's name mapped to its rendered text, `kustomization.yaml` included.
        kinds: The same for each per-tag kind's `DIR/cluster/<tag><suffix>/`. A kind the tag
            renders nothing for maps to nothing or to an empty dict. `-deferred` holds the
            role's `manifests_deferred_files`, `-verify` and `-precheck` its
            `templates/verify/` and `templates/precheck/` Jobs (D5.1a1).
            `snapshot.attach_snapshots` adds `-snapshot` last, for a published tag with
            snapshot claims (D5.2a), and `prepull.attach_prepulls` adds `-prepull`, for a
            published tag whose role sets `flux_prepull_timeout`.
        sources: Each rendered file of `files` and `-deferred` mapped to the basename of the
            template it renders from, such as `service-default.yaml.j2` for `service.yaml`.
            A file a builder writes maps to its own name, and a claim or a declared
            Secret to its default template on either path.
    """

    tag: str
    files: dict[str, str]
    kinds: dict[TagKind, dict[str, str]] = field(default_factory=dict)
    sources: dict[str, str] = field(default_factory=dict)

    def directories(self) -> dict[str, dict[str, str]]:
        """Each directory name under `DIR/cluster/` mapped to the files it holds."""
        return {self.tag: self.files} | {
            kind.name(self.tag): self.kinds[kind]
            for kind in TAG_KINDS
            if self.kinds.get(kind)
        }

    def manifest_texts(self) -> list[str]:
        """Each manifest of the tag's own directory and its deferred one, as its text.

        For a reader that asks what a role declares. A `kustomization.yaml` is no object of
        the role and is left out.
        """
        return [
            text
            for files in (self.files, self.kinds.get(DEFERRED, {}))
            for name, text in files.items()
            if name != KUSTOMIZATION
        ]

    def with_kind(self, kind: TagKind, files: dict[str, str]) -> "RenderedTag":
        """This tag with `kind`'s directory holding `files`."""
        return replace(self, kinds=self.kinds | {kind: files})

    def with_directories(self, dirs: Mapping[str, dict[str, str]]) -> "RenderedTag":
        """This tag holding `dirs`, a map shaped as `directories` returns it.

        A pass that edits every directory's text rebuilds the tag through this, so no
        per-tag kind is dropped on the way.
        """
        return replace(
            self,
            files=dirs[self.tag],
            kinds={
                kind: dirs[kind.name(self.tag)]
                for kind in TAG_KINDS
                if kind.name(self.tag) in dirs
            },
        )


def select_tags(
    requested: list[str] | None,
    services: Path = K8S_SERVICES,
    kinds: frozenset[str] = SHARED_KINDS,
) -> list[str]:
    """The sorted tags to render: `requested`, or every render target in `services`.

    A tag Flux applies is a render target too: `render_targets` keeps it, because the bundle
    publishes it.

    Raises:
        RenderRefused: A requested tag is not a render target, or a tag to
            render takes a reserved name: the root Kustomization's, `homelab`, a member of
            `kinds` or of `RESERVED_NAMES`, or any name ending in `-deferred`, `-snapshot`,
            `-prepull`, `-precheck` or `-verify` (C3 *Reserved names*, D4.2, D5.1a1).
    """
    targets = set(render_targets(services))
    tags = sorted(set(requested or targets))
    reserved = reserved_tags(tags, kinds)
    if reserved:
        raise RenderRefused(
            f"{reserved} take a name the bundle reserves for a Kustomization that is no "
            "deploy tag's: the root homelab, a SHARED_KINDS or RESERVED_NAMES member, or "
            "a name ending in -deferred, -snapshot, -prepull, -precheck or -verify, which a "
            "tag's own "
            "kinds take"
        )
    unknown = sorted(set(tags) - targets)
    if unknown:
        raise RenderRefused(f"{unknown} are not k8s render targets")
    return tags


def bundle_ordering(
    services: Path = K8S_SERVICES,
    roles: Path = K8S_ROLES,
) -> Ordering:
    """What the bundle generates `dependsOn` from: the full dependency map (D4.2).

    The map is `build_k8s_dep_map` over every k8s service, the same
    map `template_context` sorts with, never a `--role` subset, so a tag's edges do not depend on what else renders.
    The suspended tags are read over every k8s role for the same reason (D5.1b).

    Raises:
        ValueError: A role's `flux_suspend`, `flux_prune`,
            `manifests_rollout_timeout` or `flux_verify_after` is not a literal
            (`role_defaults`).
    """
    tags = k8s_tags(services)
    defaults, problems = role_defaults(tags, roles)
    if problems:
        raise ValueError("; ".join(problems))
    k8s = k8s_services(services)
    group = shared_vars()
    return Ordering(
        deps=build_k8s_dep_map(k8s, str(K8S_ROLES)),
        applies_last=frozenset(K8S_APPLIES_LAST),
        namespace_roles={
            str(group[var]): role for var, role in NAMESPACE_ROLE_VARS.items()
        },
        suspended=frozenset(tag for tag, own in defaults.items() if own.suspend),
        workload_namespace=str(group["k8s_namespace"]),
        verify_after={
            tag: list(own.verify_after)
            for tag, own in defaults.items()
            if own.verify_after
        },
    )


def _sources(
    tag: str, names: set[str], own_only: bool, templates: Path | None = None
) -> dict[str, Path]:
    """The template each manifest basename renders from, as the manifests role resolves it.

    The role's own `<templates>/<name>.j2` wins, `templates` defaulting to the tree role's
    `templates/`. A basename in `SHARED_MANIFEST_DEFAULTS` the role ships no template for takes
    the shared default, unless `own_only`, as for deferred files.

    Raises:
        RenderError: A basename has no template, which Ansible reports as "Could not find or
            access" the template.
    """
    templates = templates or K8S_ROLES / tag / "templates"
    sources = {}
    for name in sorted(names):
        own = templates / f"{name}.j2"
        if own.is_file():
            sources[name] = own
        elif not own_only and name in SHARED_MANIFEST_DEFAULTS:
            sources[name] = SHARED_TPL / SHARED_MANIFEST_DEFAULTS[name]
        else:
            raise RenderError(
                f"{tag}: {name} is in its file list and has no template {own}"
            )
    return sources


def tag_context(
    role_dir: Path,
    tag: str,
    overrides: dict,
    inventory: Inventory = REPO_INVENTORY,
) -> dict:
    """`template_context` with `container_item`, the entry the role templates read, set to `tag`'s."""
    ctx = template_context(role_dir, overrides, inventory)
    ctx["container_item"] = next(e for e in ctx["services"] if e["name"] == tag)
    return ctx


def role_context(
    tag: str,
    stubs: dict,
    built: dict[str, str] | None = None,
    roles: Path = K8S_ROLES,
    inventory: Inventory = REPO_INVENTORY,
) -> tuple[dict, dict]:
    """The variables `tag`'s templates render with, and the include vars that decide its files.

    Args:
        tag: The deploy tag.
        stubs: The extra vars that outrank every other layer: a mode's secret values.
        built: The images `tag`'s role builds, each mapped to its content tag. None computes
            them here.
        roles: The role tree `tag`'s role is read from.
        inventory: Where the inventory files live.

    Returns:
        The context, then the resolved `INCLUDE_KEYS` of the role's defaults.

    Raises:
        RenderError: A layer will not resolve, or a role task's expression fails.
    """
    role_dir = roles / tag
    try:
        ctx = tag_context(role_dir, tag, stubs, inventory)
        # A role default can read a derived fact, as every `*_k8s_image` built here reads
        # `k8s_built_image_tags`. The first pass leaves such a default undefined, so the facts
        # go in as the overrides of a second pass, above every file layer.
        # The stub file's extra vars outrank them in turn.
        facts = derived_facts(role_dir, ctx, built)
        ctx = tag_context(role_dir, tag, {**facts, **stubs}, inventory)
    except (ValueError, jinja2.TemplateError) as exc:
        raise RenderError(f"{tag}: {exc}") from exc
    # The strict context leaves a value that will not resolve undefined, which a render key
    # must not be: an undefined file list would fall back to the derived one unseen.
    unresolved = sorted((INCLUDE_KEYS & render_defaults(role_dir).keys()) - ctx.keys())
    if unresolved:
        raise RenderError(f"{tag}: its render keys {unresolved} do not resolve")
    include = {k: ctx[k] for k in INCLUDE_KEYS if k in ctx}
    return {**ctx, "manifests_service": tag}, include


def render_tag(
    tag: str,
    stubs: dict,
    built: dict[str, str] | None = None,
    roles: Path = K8S_ROLES,
    inventory: Inventory = REPO_INVENTORY,
) -> RenderedTag:
    """Render every file the manifests role writes for `tag`, with a `kustomization.yaml` each.

    The role's `templates/verify/` and `templates/precheck/` render too, into
    the `-verify` and `-precheck` entries of `RenderedTag.kinds`.

    Args:
        tag: The deploy tag.
        stubs: The extra vars that outrank every other layer: a mode's secret values.
        built: The images `tag`'s role builds, each mapped to its content tag, as the
            caller computed them for `DIR/images/tags.json`. None computes them here.
        roles: The role tree `tag`'s role is read from; a test passes a fixture copy.
        inventory: Where the inventory files live; a test passes a fixture's.

    Raises:
        RenderError: A template fails to render, a strict undefined among the causes, a
            listed basename has no template, or `builder.tag_files` refuses the role.
    """
    role_dir = roles / tag
    ctx, include = role_context(tag, stubs, built, roles, inventory)
    entry = ctx["container_item"]
    refusal = sync_suspend_refusal(tag, ansible_bool(ctx.get(SYNC_SUSPEND_KEY, False)))
    if refusal:
        raise RenderError(refusal)
    files = resolved_manifest_files(tag, roles, entry=entry)
    if "manifests_files" in include:
        files = set(include["manifests_files"])
    deferred = set(include.get("manifests_deferred_files") or [])
    # Through `bool`, as the render tasks read it: an include's quoted "false" is False.
    prune = ansible_bool(include.get("manifests_prune", MANIFESTS_PRUNE_DEFAULT))

    env = renderer_env(role_dir / "templates", ctx)

    def render(path: Path, out_name: str, wrap: bool, **loop_vars) -> str:
        vars_ = {**ctx, **loop_vars}
        if wrap:
            vars_["manifests_label_src"] = str(path)
            path = LABEL_WRAPPER
        try:
            return render_file(env, loader_name(env, path), vars_)
        except (jinja2.TemplateError, ValueError) as exc:
            raise RenderError(f"{tag}/{out_name} from {path.name}: {exc}") from exc

    rendered = {}
    sources = {}
    templates = role_dir / "templates"
    from_builder = has_builder(role_dir)
    secrets = secret_entries(tag, ctx.get("render_secrets"), stubs)
    documents = {}
    if from_builder:
        listed = "manifests_files" in include
        rendered, documents = builder.tag_files(
            tag, role_dir, ctx, files, deferred, listed, prune, secrets
        )
        sources = {name: name for name in rendered}
        later = {name: rendered.pop(name) for name in sorted(deferred)}
    else:
        for name, src in _sources(tag, files, False, templates).items():
            rendered[name] = render(src, name, prune, item=name)
            sources[name] = src.name
        later = {}
        for name, src in _sources(tag, deferred, True, templates).items():
            later[name] = render(src, name, False, item=name)
            sources[name] = src.name
        for claim in ctx.get("k8s_claims") or []:
            name = f"claim-{claim['name']}.yaml"
            rendered[name] = render(CLAIM_TEMPLATE, name, prune, manifests_claim=claim)
        for entry in secrets:
            name = declared_secret_file(entry["name"])
            if name in rendered:
                raise RenderError(
                    f"{tag}: render_secrets entry `{entry['name']}` writes {name}, "
                    "which the role's templates already render"
                )
            rendered[name] = render(
                SECRET_TEMPLATE, name, prune, manifests_secret=entry
            )
    for claim in ctx.get("k8s_claims") or []:
        sources[f"claim-{claim['name']}.yaml"] = CLAIM_TEMPLATE.name
    for entry in secrets:
        sources[declared_secret_file(entry["name"])] = SECRET_TEMPLATE.name
    rendered[KUSTOMIZATION] = kustomization_text(list(rendered))

    if later:
        later[KUSTOMIZATION] = kustomization_text(list(later))

    # DECIDED: `-verify` renders for every tag, as `-deferred` does, and only a published
    # tag gets the Kustomization that applies it (D5's *How a role declares a verify Job*).
    # `-precheck` follows the same rule.
    # Every Job Flux applies runs `flux_job_image`, a flux role default no other role's
    # context holds. Passing it here keeps a verify template from `lookup()`ing the flux
    # defaults, which `land.sh`'s cross-role scan would read as the role depending on them.
    # The helper's, the parser's and the verify legs' text come the same way, so a fix to
    # any of them does not redeploy every verifying role.
    job_vars = {}
    if any(ships_jobs(tag, kind, roles) for kind in (VERIFY, PRECHECK)):
        job_vars = {
            "flux_job_image": flux_job_image(),
            "flux_job_connect": FLUX_JOB_CONNECT.read_text(),
            "flux_job_parse": FLUX_JOB_PARSE.read_text(),
            "flux_job_verify": FLUX_JOB_VERIFY.read_text(),
        }
    kinds = {DEFERRED: later} if later else {}
    for kind in (VERIFY, PRECHECK):
        if from_builder:
            jobs = builder.job_files(tag, role_dir, {**ctx, **job_vars}, kind)
        else:
            names = set(verify_files([tag], roles, kind)[tag])
            jobs = {
                name: render(
                    src,
                    name,
                    False,
                    item=name,
                    manifests_documents=documents,
                    **job_vars,
                )
                for name, src in _sources(
                    tag, names, True, kind.templates(templates)
                ).items()
            }
        if jobs:
            jobs[KUSTOMIZATION] = kustomization_text(list(jobs))
            kinds[kind] = jobs
    return RenderedTag(tag, rendered, kinds, sources=sources)


_SecretEntry = keys_model("SecretEntry", ("name", "namespace", "string_data"))


def secret_entries(tag: str, value: object, secrets: Mapping) -> list[dict]:
    """The `render_secrets` entries of `tag`'s role, each checked against its shape.

    An entry is `{name, string_data}` with an optional `namespace`. `string_data` maps each
    Secret field to the SOPS key its value comes from, so a value must be a key of
    `secrets`, the mode's secret values. A literal or a computed value belongs in a
    template of the role's own.

    Args:
        tag: The deploy tag, for the error.
        value: The role's resolved `render_secrets`. None or empty declares nothing.
        secrets: The mode's secret values, keyed by SOPS key.

    Raises:
        RenderError: An entry is not that shape, or names a value that is no SOPS key.
    """
    if not value:
        return []
    if not isinstance(value, list):
        raise RenderError(
            f"{tag}: render_secrets must be a list, not {type(value).__name__}"
        )
    entries = []
    for i, entry in enumerate(value):
        where = f"{tag}: render_secrets[{i}]"
        if not isinstance(entry, dict):
            raise RenderError(f"{where} must be a mapping")
        unknown = key_errors(_SecretEntry, entry).unknown
        if unknown:
            raise RenderError(f"{where} has unknown keys {unknown}")
        if not isinstance(entry.get("name"), str) or not entry["name"]:
            raise RenderError(f"{where} needs a `name`")
        fields = entry.get("string_data")
        if not isinstance(fields, dict) or not fields:
            raise RenderError(
                f"{where} (`{entry['name']}`) needs a non-empty `string_data`"
            )
        unknown_keys = sorted(str(k) for k in fields.values() if k not in secrets)
        if unknown_keys:
            raise RenderError(
                f"{where} (`{entry['name']}`) maps fields to {unknown_keys}, "
                "which are not SOPS keys"
            )
        entries.append(entry)
    return entries


def flux_job_image() -> str:
    """The `flux_job_image` pin, read from the tree's flux role defaults."""
    defaults = as_object(
        yaml_fast.safe_load(FLUX_DEFAULTS.read_text()), str(FLUX_DEFAULTS)
    )
    return str(defaults["flux_job_image"])


def vendored_files(tag: str, roles: Path = K8S_ROLES) -> dict[str, str]:
    """`tag`'s vendored files by their path under `DIR/cluster/<tag>/`, each text verbatim.

    A role keeps them under `files/upstream/` and `files/patches/`, and each keeps its
    subdirectory, so no vendored name can collide with a rendered one. The text is decoded
    from the file's bytes, with no newline translation.
    """
    return {
        f"{sub}/{path.name}": path.read_bytes().decode()
        for sub, path in vendored_paths(roles / tag)
    }


def attach_vendored(
    rendered: list[RenderedTag],
    key_sets: Mapping[str, frozenset[str]] | None = None,
    roles: Path = K8S_ROLES,
) -> list[RenderedTag]:
    """`rendered` with each tag's vendored files added to its own directory (H1.1a).

    The tag's `kustomization.yaml` is rebuilt to list the upstream files under `resources`
    and the patches under `patches`. `<tag>-deferred` gets none.

    DECIDED: attached last, after the restart stamp, the prune label and the SOPS copies,
    because each of those edits rendered text or rebuilds the kustomization. Upstream bytes
    stay as upstream wrote them, so the sha256 pin still describes what Flux applies. A
    Namespace in an upstream file therefore carries no prune label; the plumbing tags that
    vendor set `flux_prune: false`, which leaves every object of the tag in place anyway.

    Args:
        rendered: The rendered tags.
        key_sets: A placeholder render's key set per directory. When passed, a tag whose
            own directory holds a placeholder and whose role vendors files is refused, so
            that directory never substitutes and no `${` in upstream bytes reaches Flux's
            substitution (C1 *Vendored files*). A stub render passes none.
        roles: The role tree the vendored files are read from.

    Raises:
        RenderError: A tag that vendors files holds a placeholder.
    """
    attached = []
    for tag in rendered:
        vendored = vendored_files(tag.tag, roles)
        if not vendored:
            attached.append(tag)
            continue
        keys = sorted((key_sets or {}).get(tag.tag) or ())
        if keys:
            raise RenderError(
                f"{tag.tag} vendors {sorted(vendored)} and its render holds the "
                f"placeholders {keys}. A directory with vendored files must not substitute "
                "(C1 *Vendored files*): move the templates that read a secret to a tag of "
                "their own"
            )
        files = {k: v for k, v in tag.files.items() if k != KUSTOMIZATION}
        files |= vendored
        files[KUSTOMIZATION] = kustomization_text(list(files))
        attached.append(replace(tag, files=files))
    return attached


def write_cluster(rendered: list[RenderedTag], out: Path) -> list[Path]:
    """Write each tag's directories under `out/cluster/`, and return the files written.

    Raises:
        RenderRefused: A directory to write already holds a file, which a stale render would
            leave behind beside the new one. Checked for every directory before any write.
    """
    cluster = out / "cluster"
    dirs = {name: files for r in rendered for name, files in r.directories().items()}
    occupied = sorted(
        name
        for name in dirs
        if (cluster / name).is_dir() and any((cluster / name).iterdir())
    )
    if occupied:
        raise RenderRefused(
            f"{cluster} already holds {occupied}; render into an empty --out"
        )
    written = []
    for name, files in sorted(dirs.items()):
        dest = cluster / name
        dest.mkdir(parents=True, exist_ok=True)
        for file, text in sorted(files.items()):
            # A vendored file sits one directory down, under `upstream/` or `patches/`.
            (dest / file).parent.mkdir(parents=True, exist_ok=True)
            (dest / file).write_text(text)
            written.append(dest / file)
    return written
