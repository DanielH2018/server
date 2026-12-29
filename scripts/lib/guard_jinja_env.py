#!/usr/bin/env python3
"""The Jinja environment every render guard uses, carrying the Ansible-dialect filters.

A guard that built its own environment over ``render_guard.make_env`` and registered its own
subset of filters would render a template clean under one guard and fail it under another for
no reason a reader could derive from the template.

This module registers ONE set: ``renderer_lib/jinja_filters.py``'s reimplementations and this repo's
own filters in ``renderer/template_filters/``, each wrapped by ``as_filter``. ``to_json`` is ``k8s_yaml.to_json_stub``, because a guard renders secrets
as ``StubUndefined``, and plain-data JSON would abort the render this module exists to
complete. The renderer's own environment replaces it with ``filters.to_json``.

It re-exports ``render_guard.make_env``, the one environment factory, so a caller builds a
filtered environment as ``register_ansible_filters(make_env(...))`` from one import.

The module has two tiers. Its TOP LEVEL is the light tier, and carries ``ansible_bool``
for ``lib.k8s_context``. ``register_ansible_filters`` is the heavy tier, and imports the
filter modules when it is first called. Nothing here loads ansible-core.

Imported as ``from lib.guard_jinja_env import ...`` after the caller's own ``sys.path``
bootstrap puts ``scripts/`` on the path (``.claude/rules/python-layout.md``).
"""

import functools
from pathlib import Path
from types import FunctionType
from typing import cast

from jinja2 import Environment, Undefined

from lib.k8s_yaml import to_json_stub
from lib.render_guard import (
    SHARED_TPL,
    StubUndefined,
    make_env,
)

__all__ = [
    "BOOLEANS_FALSE",
    "BOOLEANS_TRUE",
    "FilterError",
    "ansible_bool",
    "as_filter",
    "make_env",
    "register_ansible_filters",
    "repo_filters",
    "template_env",
]


# ansible-core 2.22's `to_bool` tables.
BOOLEANS_TRUE = frozenset({"yes", "true", "1", "on"})
BOOLEANS_FALSE = frozenset({"no", "false", "0", "off"})


def ansible_bool(value: object) -> bool:
    """Mirror Ansible's `bool` Jinja filter, `ansible.plugins.filter.core.to_bool`.

    The filter every environment registers, the renderer's and the guards' alike. It keeps
    `to_bool`'s tables because the templates' `| bool` was written against them: a string such
    as `"false"` reads as False, where Python's bool() and plain Jinja truthiness read any
    non-empty string as True. A stub that called bool() would agree on real booleans and
    disagree on exactly the strings the filter exists for.

    The filter is `to_bool`, NOT `module_utils.parsing.convert_bool.boolean` — that one serves
    module argument parsing and accepts `t`, `y`, `f`, `n` and any non-zero int. Mirroring
    `boolean` would render `'t'`, `'y'`, `2`, `-1` and `' True '` as True under the guard and
    False in the renderer. `to_bool` lowercases without stripping, stringifies
    ints (so `bool` lands in the tables), and coerces anything outside the tables with
    `value == 1` — a fallback it deprecates for removal in ansible-core 2.23. This mirrors the
    pinned filter's control flow, fallback included; the parity test flags the removal.
    """
    if isinstance(value, str):
        check = value.lower()
    elif isinstance(value, int):  # bool is an int
        check = str(value).lower()
    else:
        check = value
    try:
        if check in BOOLEANS_TRUE:
            return True
        if check in BOOLEANS_FALSE:
            return False
        return bool(check == 1)
    except TypeError:  # unhashable, e.g. a list or dict
        return False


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

    Each is wrapped by `as_filter`. The modules load on the first call, so the light tier
    above imports none of them.
    """
    from renderer.template_filters import (
        authelia_access,
        homepage_tiles,
        ingress_probes,
        longhorn_groups,
        scrape_jobs,
        service_tier,
    )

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


def register_ansible_filters(env: Environment) -> Environment:
    """Register on ``env`` the Ansible filters and tests this repo's templates reach for.

    ``bool`` is ``ansible_bool`` rather than Python's ``bool()``: ``bool("false")`` is True,
    so Python's would render ``{% if x | bool %}`` over a string the opposite way from what
    the template was written for, the divergence ``| bool`` is written to prevent.

    ``to_uuid`` is a deterministic UUIDv5, so a stub would render a different file each run.
    ``mandatory`` returns its input, so a guard's tracking Undefined passes through it and is
    judged by name as usual.

    ``authelia_service_rules`` is one of this repo's own template filters: authelia's config
    Secret derives its per-service access_control rules through it, and it raises on a gated
    entry with no ``auth_tier``. observability's blackbox probe jobs ask ``in_service_tier``
    whether a service's target pages critical, and it raises on an entry name it cannot find.
    observability's Prometheus config renders its plain scrape jobs through ``scrape_jobs``,
    and each owning role reads its exporter's port through ``metrics_port``; both raise on a
    malformed ``metrics`` item. Its hand-written jobs read their entry's own port through
    ``entry_port``, which raises on an entry name it cannot find. observability's ingress probe
    targets derive from ``ingress_probe_targets``, which raises on a malformed ``probe`` key.
    homepage's tiles build their links and ClusterIP widget URLs through ``homepage_href`` and
    ``homepage_widget_url``, which raise on an entry that lacks the route or the
    ``homepage_widget`` key. The restore drill names the label prefix, the opt-out group and
    the B2 target through ``longhorn_backup_name``. longhorn-reconcile's ConfigMap computes the
    three tier lists with ``longhorn_r2_claims``, ``longhorn_weekly_claims`` and
    ``longhorn_nobackup_claims``, which raise on a shard outside 0-6 or a claim declared twice.
    Registering the real ones makes those failures reach the guard.

    ``regex_replace``, ``mandatory``, ``to_uuid`` and ``dirname`` serve host component
    templates.

    Args:
        env: The environment to register on, modified in place.

    Returns:
        ``env``, so a caller can build and register in one expression.
    """
    from renderer.renderer_lib import jinja_filters as filters

    env.filters["bool"] = ansible_bool
    env.filters["dirname"] = filters.dirname
    env.filters["regex_replace"] = filters.regex_replace
    env.filters["mandatory"] = filters.mandatory
    env.filters["to_uuid"] = filters.to_uuid
    env.filters["to_json"] = to_json_stub
    env.filters.update(repo_filters())
    env.tests["search"] = filters.search
    return env


def template_env(
    template_dir: Path, undefined_cls: type[Undefined] = StubUndefined
) -> Environment:
    """The environment for one template directory plus the shared ``k8s/templates/``.

    Every guard loads that pair — a role's own templates and the shared fragments they include —
    so the pair lives here rather than in each guard's call.
    """
    return register_ansible_filters(
        make_env([template_dir, SHARED_TPL], undefined_cls=undefined_cls)
    )
