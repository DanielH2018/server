#!/usr/bin/env python3
"""Ansible's variable semantics, reproduced for the k8s manifest render guard.

These are the pieces that decide what a manifest renders WITH — the recursive expansion Ansible
does on a variable's value, and a role's resolved defaults. The layering of those into one
render context, in Ansible's precedence, is `lib.render_context`. The `bool` filter that expansion registers is
`lib.guard_jinja_env.ansible_bool`, the one its `register_ansible_filters` gives every render
guard.
"""

import functools
import re
from typing import cast
from collections.abc import Callable, Mapping

from jinja2 import Environment, StrictUndefined, Template, Undefined
from jinja2.environment import TemplateExpression

from lib.container_entry import ContainerEntry
from lib.guard_jinja_env import ansible_bool
from lib.render_guard import (
    SHARED_TPL,
    StubUndefined,
    make_env,
    pad_to_source_newlines,
)

__all__ = [
    "failed_key",
    "resolve_vars",
]

# The heavy-tier filters a role's DEFAULTS call, which `resolve_vars` must evaluate. The three
# Longhorn tier lists: `longhorn-reconcile`'s defaults derive them from `containers_list`
# (H1.7a). `basename` and `dirname`: k3s's `k3s_host_coredns_tarball` is a
# `dirname`, and it rendered as STUB, with a warning, on every `probe.py applied k3s`.
# `combine`: flux's and observability's `manifests_self_rollouts` add each
# workload's namespace with it.
#
# DECIDED: lazy, not registered with `register_ansible_filters` at the top of this module. The
# heavy tier imports every template filter, and this module stays light for `probe.py monitors`.
# A wrapper here costs nothing until a default calls the filter, and then the call builds the
# heavy environment once.
_DEFAULTS_PLUGIN_FILTERS = (
    "longhorn_r2_claims",
    "longhorn_weekly_claims",
    "longhorn_nobackup_claims",
    "basename",
    "dirname",
    "combine",
)

_DEFAULTS_PLUGIN_TESTS = ("search",)


@functools.cache
def _heavy_env() -> Environment:
    """The environment `register_ansible_filters` builds, imported on first use."""
    from lib.guard_jinja_env import register_ansible_filters

    return register_ansible_filters(Environment())


def _plugin_filter(name: str) -> Callable[..., object]:
    return _heavy_env().filters[name]


def _plugin_test(name: str) -> Callable[..., object]:
    return _heavy_env().tests[name]


def _lazy_plugin_filter(name: str) -> Callable[..., object]:
    def call(*args: object, **kwargs: object) -> object:
        return _plugin_filter(name)(*args, **kwargs)

    return call


def _lazy_plugin_test(name: str) -> Callable[..., object]:
    def call(*args: object, **kwargs: object) -> object:
        return _plugin_test(name)(*args, **kwargs)

    return call


# A value that is nothing but one `{{ expr }}` — no surrounding text, no second expression.
_PURE_TEMPLATE = re.compile(r"^\{\{\s*(?P<expr>[^{}]+?)\s*\}\}$")


@functools.cache
def _expansion_env(undefined_cls: type[Undefined]) -> Environment:
    """The environment `resolve_vars` expands values in, built once per undefined class."""
    env = make_env([SHARED_TPL], undefined_cls=undefined_cls)
    env.keep_trailing_newline = False
    # `bool` is an Ansible filter, not a Jinja builtin; without it a valid group_var fails to
    # render.
    env.filters["bool"] = ansible_bool
    for name in _DEFAULTS_PLUGIN_FILTERS:
        env.filters[name] = _lazy_plugin_filter(name)
    for name in _DEFAULTS_PLUGIN_TESTS:
        cast(dict[str, Callable[..., object]], env.tests)[name] = _lazy_plugin_test(
            name
        )
    return env


# A render resolves the same inventory strings once per role and pass, so each compiles once.
@functools.cache
def _compiled_template(undefined_cls: type[Undefined], source: str) -> Template:
    return _expansion_env(undefined_cls).from_string(source)


@functools.cache
def _compiled_expression(
    undefined_cls: type[Undefined], expr: str
) -> TemplateExpression:
    return _expansion_env(undefined_cls).compile_expression(
        expr, undefined_to_none=False
    )


def resolve_vars(
    values: dict,
    context: dict,
    passes: int = 5,
    undefined_cls: type[Undefined] = StubUndefined,
) -> dict:
    """Expand ``{{ ... }}`` inside variable VALUES, the way Ansible does before templating.

    Ansible resolves a variable's value recursively, so a role default like
    ``n8n_k8s_image: "{{ k8s_registry_pull_host }}/n8n:latest"`` reaches a manifest already
    expanded — and ``k8s_registry_pull_host`` is itself ``"localhost:{{ k8s_registry_port }}"``,
    so one substitution is not enough. Loading the YAML raw expands nothing, and the literal
    braces survive into the rendered manifest, where ``{`` opens a flow mapping and the document
    fails to parse. That surfaces as "invalid YAML" pointing at a perfectly good template, which
    is precisely the diagnosis this guard exists to give correctly.

    Bounded rather than looped-to-fixpoint so a self-referential value fails the render with a
    recursion the operator can see, instead of hanging CI.

    ``undefined_cls`` decides what an undefined name inside a value becomes. The default
    ``StubUndefined`` renders ``STUB`` inside text and None as a whole value. A strict class
    such as ``render_guard.StrictChainableUndefined`` raises in both places instead.

    A value rendered as text ends in as many newlines as ansible-core gives it: Jinja drops the
    source's last one, and ``pad_to_source_newlines`` adds back only those the render lacks. So
    ``"p {{ x }}\\n"`` with ``x`` ending in a newline resolves to one newline, not two.

    An exception raised while expanding a value carries a note naming that variable, which
    ``failed_key`` reads back.
    """

    def expand(node: object, ctx: Mapping[str, object]) -> object:
        """Recursively render every `{{ ... }}` string in `node`, not just a top-level one.

        Ansible templates a variable's value wherever a string sits inside it, not only when
        the whole value IS a string. A list- or dict-valued variable holding `{{ ... }}`
        therefore reaches a template already expanded; scanning only top-level strings would
        leave the literal braces in place one level further down.

        A value that is NOTHING BUT a single `{{ expr }}` is evaluated as a Jinja expression
        rather than rendered to text, so it keeps `expr`'s own type — this is what lets a role
        default alias a list- or bool-valued group_var (`netpol_baseline_node_cidrs: "{{
        k3s_cni0_gateways }}"`) rather than repeating its literal. Ansible does the same:
        confirmed against a live `ansible-playbook` run, a whole-value alias to a list
        variable comes back a list, not its `str()`. `.render()` always returns a string, so
        without this a list alias reaches a `{% for %}` loop as the literal characters of its
        Python repr — `[`, `'`, `1`, ... — silently breaking the template it aliases into.

        The shape is judged as Jinja parses it. One trailing newline still counts as a single
        expression, because Jinja drops it before parsing, and a string result is then padded
        like a text render. Any other text around the expression, such as a leading space or a
        second newline, makes the value text, as it is under Ansible.
        """
        if isinstance(node, str):
            if "{{" not in node:
                return node
            pure = _PURE_TEMPLATE.fullmatch(node.removesuffix("\n"))
            if pure:
                # `compile_expression` turns undefined into None; a strict caller must see it raise.
                value = _compiled_expression(undefined_cls, pure.group("expr"))(**ctx)
                if isinstance(value, StrictUndefined):
                    value._fail_with_undefined_error()
                if isinstance(value, Undefined):
                    return None
                if isinstance(value, str):
                    return pad_to_source_newlines(node, value)
                return value
            return pad_to_source_newlines(
                node, _compiled_template(undefined_cls, node).render(ctx)
            )
        if isinstance(node, list):
            return [expand(n, ctx) for n in node]
        # `k8s_services`' tuple of `ContainerEntry`, whose type the filters rely on.
        if type(node) is tuple:
            return tuple(expand(n, ctx) for n in node)
        if isinstance(node, ContainerEntry):
            return ContainerEntry({k: expand(v, ctx) for k, v in node.items()})
        if isinstance(node, dict):
            return {k: expand(v, ctx) for k, v in node.items()}
        return node

    resolved = dict(values)
    for _ in range(passes):
        pending = {k: v for k, v in resolved.items() if "{{" in str(v)}
        if not pending:
            break
        for key, value in pending.items():
            try:
                resolved[key] = expand(value, {**context, **resolved})
            except Exception as exc:
                exc.add_note(f"{_FAILED_KEY_NOTE}{key}")
                raise
    return resolved


_FAILED_KEY_NOTE = "resolve_vars failed on: "


def failed_key(exc: BaseException) -> str | None:
    """The variable whose value `resolve_vars` was expanding when it raised `exc`, if any."""
    for note in getattr(exc, "__notes__", ()):
        if note.startswith(_FAILED_KEY_NOTE):
            return note.removeprefix(_FAILED_KEY_NOTE)
    return None
