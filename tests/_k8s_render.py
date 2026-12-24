"""Render every k8s manifest template, for tests that need to assert on the OUTPUT.

Several guards can only be written against rendered manifests: a PVC's name and a container's
securityContext are both Jinja expressions in the template, so a text scan sees `{{ ... }}` and
silently matches nothing — which reads as "no findings" rather than "no coverage".

Each manifest text is `render_tag`'s, stub mode, with its strict undefined and its file rules.
So a guard reads what the renderer writes for a tag, the `homelab/role` label included, before
the passes that stamp restarts and swap in placeholders.
"""

import contextlib
import functools
from collections.abc import Callable, Generator, Iterator, Mapping
from types import ModuleType
from typing import Any

import jinja2
import pytest

from lib import yaml_fast
from lib.json_types import as_object
from _role_census import role_dirs
from lib.render_context import render_context
from render_share import shared_value
from renderer.renderer_lib.bundle import KUSTOMIZATION
from renderer.builders import role as builder
from renderer.renderer_lib.cluster import (
    RenderedTag,
    template_context,
    render_tag,
    role_context,
)
from renderer.renderer_lib.environment import RenderError, render_file, renderer_env
from renderer.shadow_diff import stub_vars
from lib.k8s_roles import SKIP_ROLES, k8s_entries
from lib.repo_paths import K8S_ROLES
from lib.tag_kinds import DEFERRED


def _stubs(overrides: dict | None) -> dict:
    """Every secret's stub with `overrides` on top: the extra vars a stub render takes."""
    return {**stub_vars(), **(overrides or {})}


def _render_texts(overrides: dict | None = None, *, only: frozenset[str] | None = None):
    """(role, template name, rendered TEXT) for every manifest `render_tag` writes for a role.

    `overrides` go on top of each role's context, for a guard that sets a value the inventory
    does not hold, and `only` keeps the named roles. Each entry carries its file name, such as
    `deployment.yaml` or `claim-bazarr-config.yaml`. Raises `RenderError` on a render failure
    rather than skipping it — a role that stopped rendering would otherwise quietly drop out of
    every guard built on this.
    """
    for role in _roles(only):
        yield from _tag_texts(role, render_tag(role, _stubs(overrides)))


def _roles(only: frozenset[str] | None = None):
    """Each k8s role the validator renders, sorted, narrowed to `only` when given."""
    entries = k8s_entries()
    for role_dir in role_dirs():
        role = role_dir.name
        if role in SKIP_ROLES or role not in entries:
            continue
        if only is None or role in only:
            yield role


def _tag_texts(role: str, tag: RenderedTag):
    """(role, file name, rendered TEXT) for each manifest in one role's `RenderedTag`."""
    for files in (tag.files, tag.kinds.get(DEFERRED, {})):
        for name, text in sorted(files.items()):
            if name != KUSTOMIZATION:
                yield role, name, text


def _render_all(tags: dict[str, RenderedTag]):
    """(role, template name, parsed doc) for every manifest the validator would render."""
    for role, tag in tags.items():
        for _role, name, rendered in _tag_texts(role, tag):
            _TEXTS.append((role, name, rendered))
            for doc in yaml_fast.safe_load_all(rendered):
                if isinstance(doc, dict) and doc.get("kind"):
                    yield role, name, doc


_CACHE: tuple | None = None
# Filled by `_render_all` as a side effect; reachable only through `rendered_texts()`.
_TEXTS: list[tuple[str, str, str]] = []
# Filled with _CACHE, from the same shared render. Only reachable through rendered_tags().
_TAGS: dict[str, RenderedTag] = {}
# A second copy of (_CACHE, _TAGS) that no reader is handed, for `mutated()` to compare with.
_PRISTINE: tuple | None = None
# The `render_share` key of the whole render. The tree is its only input.
SHARE_KEY = ["k8s_rendered_docs"]


def render() -> tuple[tuple, tuple, dict[str, RenderedTag]]:
    """What `rendered_docs()`, `rendered_texts()` and `rendered_tags()` serve, rendered now.

    Each tag is `render_tag(role, stub_vars())`, the call the validator's `main()` makes.
    """
    _TEXTS.clear()
    tags = {role: render_tag(role, _stubs(None)) for role in _roles()}
    docs = tuple(_render_all(tags))
    return docs, tuple(_TEXTS), tags


def rendered_docs():
    """The rendered manifests, rendering the tree at most once per run.

    A full render costs ~6s, so each call site paying it separately would add tens of
    seconds to the suite. The render is a pure function of the
    repo tree, which no test writes to, so one result serves the whole session. Under xdist
    one worker renders and the rest read its pickle through `render_share`. The
    `render_share` plugin builds it when collection finishes, so the cost lands outside every
    test's timed phases.

    # DECIDED: shared docs, not deep copies. Every call site iterates and asserts; none mutates
    # a doc, and copying 323 dicts per call would spend a slice of what the cache saves. A test
    # that needs to mutate one must copy it itself — mutating in place corrupts every later
    # test in the same worker. `render_share` enforces the rule through `mutated()`.
    """
    global _CACHE, _PRISTINE
    if _CACHE is None:
        docs, texts, tags = shared_value(SHARE_KEY, render)
        _TEXTS[:] = texts
        _TAGS.clear()
        _TAGS.update(tags)
        _CACHE = docs
        pristine_docs, _texts, pristine_tags = shared_value(SHARE_KEY, render)
        _PRISTINE = (pristine_docs, pristine_tags)
    return iter(_CACHE)


def mutated() -> bool:
    """Whether a reader changed a doc or a tag of the shared render in place since it loaded.

    A changed render is dropped, so the next reader loads an unchanged copy. The texts are
    strings, which no reader can change.
    """
    global _CACHE
    if _CACHE is None or (_CACHE, _TAGS) == _PRISTINE:
        return False
    _CACHE = None
    return True


def rendered_texts():
    """(role, template name, rendered TEXT) for every manifest template.

    The docs above are what a manifest means; this is what it looks like. A reader that parses
    YAML by position has to be tested against the bytes, because re-serialising a parsed doc
    normalises exactly the formatting such a reader could trip over.
    """
    rendered_docs()
    return iter(tuple(_TEXTS))


def rendered_tags() -> dict[str, RenderedTag]:
    """Each role's stub-mode `RenderedTag`, from the shared render `rendered_docs()` reads.

    The tags are shared, not copied, as the docs are.

    Raises:
        RenderError: a template failed to render.
    """
    rendered_docs()
    return dict(_TAGS)


@contextlib.contextmanager
def sharing_tag_renders(*modules: ModuleType) -> Generator[None]:
    """Inside the block, each of `modules` serves a role's stub render from the shared render.

    For a test that drives production code which renders every role itself. The block patches
    `render_tag` in each module's namespace, as `render_share.sharing_placeholder_renders`
    does. A call with other stubs, another role tree or an unknown role renders directly.
    """
    with pytest.MonkeyPatch.context() as patch:
        for module in modules:
            patch.setattr(module, "render_tag", tag_renderer(module.render_tag))
        yield


def tag_renderer(real: Callable[..., RenderedTag]) -> Callable[..., RenderedTag]:
    """A drop-in for `render_tag` that reads the shared render for the arguments it holds."""
    shared_stubs = stub_vars()

    def render(
        tag: str, stubs: Mapping, *rest: object, **kwargs: object
    ) -> RenderedTag:
        same = not rest and kwargs in ({}, {"roles": K8S_ROLES})
        if same and stubs == shared_stubs and tag in (tags := rendered_tags()):
            return tags[tag]
        return real(tag, stubs, *rest, **kwargs)

    return render


@functools.cache
def _one_role_texts(role: str) -> tuple[tuple[str, str, str], ...]:
    return tuple(_tag_texts(role, render_tag(role, _stubs(None))))


def rendered_role_texts(role: str) -> tuple[tuple[str, str, str], ...]:
    """The entries of `rendered_texts()` whose role is `role`, rendering no other role.

    A guard over one role reads this rather than filtering the whole render, so the
    affected-test table charges it with that role's files alone. The shared render serves it
    once something has built that render; otherwise the role renders on its own, once per
    process. An unknown role returns nothing.
    """
    if _CACHE is not None:
        return tuple(entry for entry in _TEXTS if entry[0] == role)
    return _one_role_texts(role)


def rendered_role_docs(role: str) -> Iterator[tuple[str, str, Any]]:
    """The entries of `rendered_docs()` whose role is `role`, rendering no other role.

    Each call parses the texts again, so a reader may change the docs it is handed.
    """
    for _role, name, text in rendered_role_texts(role):
        for doc in yaml_fast.safe_load_all(text):
            if isinstance(doc, dict) and doc.get("kind"):
                yield role, name, doc


def prebuild(read=rendered_docs) -> None:
    """Build the `rendered_docs()` cache now, and leave a failed render for a test to report.

    A render that raises leaves `_CACHE` empty, so the first test to read the render renders
    again and fails naming the template. Raising here instead would end a collection hook's
    caller in an INTERNALERROR that names no test.

    Args:
        read: what builds the cache. A test seam; the hook passes nothing.
    """
    with contextlib.suppress(Exception):
        read()


def render_texts(
    overrides: dict, *, only: frozenset[str] | None = None
) -> tuple[tuple[str, str, str], ...]:
    """`rendered_texts()` with `overrides` laid over every role's context, uncached.

    For a census across the tree at a value the inventory does not hold — a secret set to a
    sentinel, so the census sees every role the secret's VALUE reaches, aliases included,
    where a source scan sees only the roles that spell its name.
    """
    return tuple(_render_texts(overrides, only=only))


def host_context() -> dict:
    """The resolved inventory a k8s render starts from: base context, all.yml and `hosts`.

    `render_context` with no role's defaults: the plane directory holds no defaults file. Not
    cached: resolving the inventory is cheap next to the render itself.
    """
    return render_context(K8S_ROLES, strict=True)


def render_role_template(
    role: str,
    template: str,
    overrides: dict | None = None,
) -> str:
    """One role's template rendered as text, with `overrides` laid over the role's context.

    For a guard that flips one variable, such as a `manage_*` flag, and asserts
    on what changes. `rendered_docs()` is the whole tree at inventory values; this is one
    template at values the inventory does not hold, so it is not cached and each call renders.

    The context is `role_context`'s, the one `render_tag` renders with. Role defaults go under
    the inventory, which is Ansible's own precedence. `overrides` go in before anything
    resolves, so a default derived from an overridden flag (traefik's `k8s_claims` from
    `traefik_k8s_manage_acme`) follows the flag. A name no layer supplies fails the render, so
    a guard passes every variable a caller role hands over.

    A `template` that does not end in `.j2` names a manifest file of a role with a builder,
    such as karma's `configmap.yaml`. It renders through the builder, unlabelled as a
    template is.
    """
    ctx = (
        _inventory_context(role)
        if not overrides
        else _template_context(role, overrides)
    )
    if not template.endswith(".j2"):
        files = (
            _built_files(role)
            if not overrides
            else builder.texts(builder.build(K8S_ROLES / role, ctx), None)
        )
        assert template in files, (
            f"{role}'s builder writes {sorted(files)}, and no {template}"
        )
        return files[template]
    env = renderer_env(K8S_ROLES / role / "templates")
    try:
        return render_file(env, template, ctx)
    except jinja2.TemplateError as exc:
        raise AssertionError(
            f"{role}/{template} failed to render with {overrides}: "
            f"{type(exc).__name__}: {exc}"
        ) from exc


@functools.cache
def _built_files(role: str) -> dict[str, str]:
    """Every file `role`'s builder writes at inventory values, built once per process."""
    return builder.texts(
        builder.build(K8S_ROLES / role, _inventory_context(role)), None
    )


@functools.cache
def _entry_names() -> frozenset[str]:
    return frozenset(c["name"] for c in host_context()["services"])


@functools.cache
def _inventory_context(role: str) -> dict:
    """`_template_context` at inventory values, once per process: a context costs about 100ms."""
    return _template_context(role, None)


def _template_context(role: str, overrides: dict | None) -> dict:
    """The context one role's template renders with, for a role in no service entry too."""
    stubs = _stubs(overrides)
    if role in _entry_names():
        return role_context(role, stubs)
    return {
        **template_context(K8S_ROLES / role, stubs),
        "manifests_service": role,
    }


def render_pod_env(role: str, overrides: dict | None = None) -> dict[str, str]:
    """The environment a role's first container receives, rendered: env var -> value.

    The `deployment.yaml` Deployment's `env` values over the `<role>-env` Secret's
    `stringData`, the precedence Kubernetes gives `env` over `envFrom`. The bridges keep only
    credentials in the Secret and every setting in `env`, so a guard reading either alone sees
    half the pod's environment.
    """
    files = render_tag(role, _stubs(overrides)).files
    docs: list[dict] = [
        doc
        for text in files.values()
        for doc in yaml_fast.safe_load_all(text)
        if isinstance(doc, dict)
    ]
    secrets = [
        doc
        for doc in docs
        if doc.get("kind") == "Secret" and doc["metadata"]["name"] == f"{role}-env"
    ]
    assert len(secrets) == 1, f"{role} renders {len(secrets)} Secrets named {role}-env"
    data = secrets[0]
    workload: dict = as_object(
        yaml_fast.safe_load(files["deployment.yaml"]), f"{role} deployment.yaml"
    )
    container = workload["spec"]["template"]["spec"]["containers"][0]
    plain = {e["name"]: e["value"] for e in container.get("env", []) if "value" in e}
    return {**data["stringData"], **plain}


# `_render_all` skips `Dockerfile*` because its output feeds a YAML parse.
def traefik_static_config(overrides: dict | None = None) -> dict:
    """Traefik's static config itself, parsed, not the ConfigMap that wraps it.

    `static-config.yaml`'s data value is a block scalar, so the config is a STRING at the
    manifest level and has to be parsed a second time. Checked on the render rather than the
    template's text: the indirection trap in `textual-guard-checks-break-on-indirection`.
    """
    doc: dict = as_object(
        yaml_fast.safe_load(
            render_role_template("traefik", "static-config.yaml", overrides)
        ),
        "traefik static-config.yaml",
    )
    return as_object(yaml_fast.safe_load(doc["data"]["traefik.yml"]), "traefik.yml")


BUILD_TEMPLATE_GLOB = "Dockerfile*.j2"

BUILD_ROLES = frozenset(
    {
        "code-server",
        "homelab-mcp",
        "ical-proxy",
        "karakeep",
        "n8n",
        "nut",
        "pi-peer-backup",
        "valheim",
        "vault-mcp",
    }
)

_BUILD_TEXTS: tuple[tuple[str, str, str], ...] | None = None


def _render_build_files(overrides: dict | None = None):
    entries = k8s_entries()
    for role_dir in role_dirs():
        role = role_dir.name
        if role in SKIP_ROLES or role not in entries:
            continue
        templates = sorted(role_dir.glob(f"templates/{BUILD_TEMPLATE_GLOB}"))
        if not templates:
            continue
        ctx = role_context(role, _stubs(overrides))
        env = renderer_env(role_dir / "templates")
        for tpl in templates:
            try:
                yield role, tpl.name, render_file(env, tpl.name, ctx)
            except jinja2.TemplateError as exc:
                raise RenderError(f"{role}/{tpl.name}: {exc}") from exc


def rendered_build_texts() -> tuple[tuple[str, str, str], ...]:
    """(role, template name, rendered TEXT) for every k8s role's `Dockerfile*.j2`.

    What the BUILD reads, not what produces it: a pin a role default supplies arrives expanded
    here, where a source scan sees `{{ ... }}` and matches nothing. Raises on a render failure
    for the reason `_render_all` does — a template that stopped rendering would otherwise drop
    out of every guard built on this.

    Cached for the process, like `rendered_docs`.
    """
    global _BUILD_TEXTS
    if _BUILD_TEXTS is None:
        _BUILD_TEXTS = tuple(_render_build_files())
    return _BUILD_TEXTS


def render_build_texts(overrides: dict) -> tuple[tuple[str, str, str], ...]:
    """`rendered_build_texts()` with `overrides` laid over every role's context, uncached.

    The build-file counterpart of `render_texts`, for a census at a sentinel value.
    """
    return tuple(_render_build_files(overrides))


def rendered_build_text(role: str, template: str = "Dockerfile.j2") -> str:
    """One entry of `rendered_build_texts`, by role and template name.

    Fails naming the template when the set does not hold it, so a guard over a renamed
    Dockerfile reads as a failure rather than as a pass over nothing.
    """
    for name, tpl, text in rendered_build_texts():
        if (name, tpl) == (role, template):
            return text
    raise AssertionError(
        f"{role}/{template} is not among the rendered build files: "
        f"{sorted((n, t) for n, t, _ in rendered_build_texts())}"
    )


def rendered_k8s_text(role: str, template: str) -> str:
    """One entry of `rendered_texts`, by role and template name.

    The k8s counterpart of `_setup_render.rendered_component_text` and
    `_shell_render.rendered_shell_text`. Fails naming the template when the render set does not
    hold it — a role outside `k8s_entries()`, a template in a nested `templates/` subdirectory
    (which `_render_texts` does not glob), or a renamed file. Each of those would otherwise
    hand a guard a render of nothing.
    """
    texts = [text for _r, t, text in rendered_role_texts(role) if t == template]
    if not texts:
        raise AssertionError(
            f"k8s/{role}/{template} is not among the rendered manifests: "
            f"{sorted((r, t) for r, t, _ in rendered_texts())}"
        )
    return "\n".join(texts)


def pod_template(doc: dict) -> dict:
    """The pod template a rendered workload stamps its pods from, or {} if it has none.

    A Deployment's pod template is `spec.template`. A CronJob's is one level deeper, at
    `spec.jobTemplate.spec.template`; reading a CronJob the Deployment way silently returns
    {}, so a guard over it passes having checked nothing. Explicit nulls read as absent.
    """
    spec = doc.get("spec") or {}
    if doc.get("kind") == "CronJob":
        spec = (spec.get("jobTemplate") or {}).get("spec") or {}
    return spec.get("template") or {}


def pod_spec(doc: dict) -> dict:
    """The pod spec of a rendered workload, CronJobs included, or {} if it has none."""
    return pod_template(doc).get("spec") or {}
