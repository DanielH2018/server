"""The strict Jinja environment every template, variable value and task expression renders in.

`builders.payload.payload` renders a role's payload template here, and
`image_context.context_data` renders a build's context. Both read one environment, so the two
see the same filters.

Typical usage example:

    env = renderer_env(K8S_ROLES / "nut" / "templates")
    text = render_file(env, "config/upsd.conf.j2", ctx)
"""

import functools
import warnings
from pathlib import Path
from types import FunctionType
from typing import Any, cast

import jinja2

from lib.role_files import repo_file, role_file
from renderer.renderer_lib import jinja_filters as filters
from renderer.renderer_lib.dialect import FILTERS, TESTS
from renderer.template_filters import (
    authelia_access,
    homepage_tiles,
    ingress_probes,
    longhorn_groups,
    scrape_jobs,
    service_tier,
)


class StrictChainableUndefined(jinja2.ChainableUndefined, jinja2.StrictUndefined):
    """An undefined that raises when it is printed, iterated or tested, as Ansible's does.

    It stays chainable, so `hosts['x'].missing | default('y')` still renders its default,
    as it does under Ansible.
    """


class RenderError(RuntimeError):
    """A template that failed to render; nothing has been written."""


class FilterError(ValueError):
    """A filter that refused its input. The message opens with the filter's name.

    The renderer reads it as the `ValueError` it is, so a caller that catches `ValueError`
    still sees the refusal.
    """


def as_filter(func: FunctionType) -> FunctionType:
    """`func` as a template calls it: a `ValueError` re-raised as `FilterError`.

    The message opens with `<func's name>: `, which is the name the filter registers under, so
    a render failure names the filter that refused rather than only the template. A
    `FilterError` from a filter `func` calls passes through unprefixed.
    """

    @functools.wraps(func)
    def wrapped(*args: object, **kwargs: object) -> object:
        try:
            return func(*args, **kwargs)
        except FilterError:
            raise
        except ValueError as exc:
            raise FilterError(f"{func.__name__}: {exc}") from exc

    return cast(FunctionType, wrapped)


def repo_filters() -> dict[str, FunctionType]:
    """This repo's own filters, keyed by the function's name, which templates call them by.

    Each is wrapped by `as_filter`, so a filter's refusal names the filter.
    """
    funcs: tuple[FunctionType, ...] = (
        authelia_access.authelia_service_rules,
        homepage_tiles.homepage_href,
        homepage_tiles.homepage_widget_url,
        ingress_probes.ingress_probe_targets,
        longhorn_groups.longhorn_backup_name,
        longhorn_groups.longhorn_nobackup_claims,
        longhorn_groups.longhorn_r2_claims,
        longhorn_groups.longhorn_weekly_claims,
        scrape_jobs.entry_port,
        scrape_jobs.metrics_port,
        scrape_jobs.scrape_jobs,
        service_tier.in_service_tier,
    )
    return {func.__name__: as_filter(func) for func in funcs}


def strict_env(*dirs: Path) -> jinja2.Environment:
    """The strict environment over the template directories `dirs`, with every filter.

    Host and package modes, the variable values and the tests render here. Its whitespace flags
    match Ansible's Templar. It drops a last newline, and `render_file` pads as Ansible does, so
    an `{% include %}` loses its last one. Its globals are `lib.role_files`' `role_file` and
    `repo_file`.

    With no `dirs` the loader is empty, which renders a text or an expression.
    """
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader([str(d) for d in dirs]),
        undefined=StrictChainableUndefined,
        trim_blocks=True,
        lstrip_blocks=False,
        keep_trailing_newline=False,
    )
    # jinja2 leaves `Environment.globals` unannotated, so its inferred type rejects a callable.
    cast(dict[str, Any], env.globals).update(
        role_file=role_file,
        repo_file=repo_file,
    )
    env.filters["bool"] = filters.ansible_bool
    env.filters["dirname"] = filters.dirname
    env.filters["regex_replace"] = filters.regex_replace
    env.filters["mandatory"] = filters.mandatory
    env.filters["to_uuid"] = filters.to_uuid
    env.filters["to_json"] = filters.to_json
    env.filters.update(repo_filters())
    env.tests["search"] = filters.search
    return env


def renderer_env(templates: Path) -> jinja2.Environment:
    """The strict environment a role's templates render in, over the role's own directory.

    The template census in `scripts/renderer/tests/` parses every template through this
    environment, so a filter or test the renderer lacks fails there before a render meets it.
    It holds only the filters and tests in `dialect`, so a template that uses any other fails
    when it compiles, with Jinja's error naming the construct.
    """
    env = strict_env(templates)
    env.filters = {name: env.filters[name] for name in FILTERS}
    env.tests = {name: env.tests[name] for name in TESTS}
    return env


def pad_to_source_newlines(source: str, text: str) -> str:
    """`text`, padded with newlines until it ends in as many as `source` does.

    This is ansible-core's `TemplateEngine._post_render_mutation`, which the template module,
    the template lookup and var resolution all apply. It pairs with an environment whose
    `keep_trailing_newline` is False: Jinja drops the source's last newline, and the engine
    appends only the newlines the render comes up short. A render that already ends in enough
    keeps its own, so the label wrapper's closing `}}` line adds none after the YAML dump's.
    """
    missing = _newlines_at_end(source) - _newlines_at_end(text)
    return text + "\n" * missing if missing > 0 else text


def _newlines_at_end(text: str) -> int:
    return len(text) - len(text.rstrip("\n"))


def render_file(env: jinja2.Environment, name: str, variables: dict) -> str:
    """Template `name` on `env`'s loader, rendered to the text the `template` module writes."""
    source, _, _ = cast(jinja2.BaseLoader, env.loader).get_source(env, name)
    return pad_to_source_newlines(source, env.get_template(name).render(variables))


def lookup_render(env: jinja2.Environment, path: Path, variables: dict) -> str:
    """The template `path` rendered with `variables`, found as Ansible's lookup finds it.

    A relative name resolves on `env`'s search path. An absolute path under that search path
    renders through the loader, and one outside it renders from its own text.
    """
    if not path.is_absolute():
        return render_file(env, path.as_posix(), variables)
    try:
        name = loader_name(env, path)
    except RenderError:
        source = path.read_text()
        return pad_to_source_newlines(source, env.from_string(source).render(variables))
    return render_file(env, name, variables)


def loader_name(env: jinja2.Environment, path: Path) -> str:
    """`path` as a name `env`'s loader resolves, relative to the first search path holding it.

    Raises:
        RenderError: `path` lies under none of the loader's search paths.
    """
    for root in cast(jinja2.FileSystemLoader, env.loader).searchpath:
        if path.is_relative_to(root):
            return path.relative_to(root).as_posix()
    raise RenderError(f"{path} is outside the role's templates")


def evaluate(env: jinja2.Environment, expression: str, variables: dict) -> object:
    """A task's templated value, as Ansible's templar returns it for a `set_fact`.

    A value that is one `{{ ... }}` expression and nothing else keeps its native type, so a
    dict stays a dict. Any other value renders to a string.
    """
    inner = expression[2:-2]
    # Jinja warns on an unknown escape such as a regex; Ansible only prints that warning.
    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore", ".*invalid escape sequence", DeprecationWarning
        )
        if (
            expression.startswith("{{")
            and expression.endswith("}}")
            and "{{" not in inner
        ):
            return env.compile_expression(inner, undefined_to_none=False)(**variables)
        return pad_to_source_newlines(
            expression, env.from_string(expression).render(variables)
        )
