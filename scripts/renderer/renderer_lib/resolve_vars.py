"""Ansible's variable semantics: the recursive expansion of `{{ ... }}` inside a variable's value.

`context.render_context` layers the values this resolves, in Ansible's precedence.
"""

import functools
import re
from collections.abc import Mapping

from jinja2 import Environment, StrictUndefined, Template
from jinja2.environment import TemplateExpression

from lib.container_entry import ContainerEntry
from renderer.renderer_lib.environment import pad_to_source_newlines, strict_env

# A value that is nothing but one `{{ expr }}` — no surrounding text, no second expression.
_PURE_TEMPLATE = re.compile(r"^\{\{\s*(?P<expr>[^{}]+?)\s*\}\}$")


# One environment, and each source compiled once: a render resolves the same inventory strings
# for every role and pass.
@functools.cache
def _env() -> Environment:
    return strict_env()


@functools.cache
def _compiled_template(source: str) -> Template:
    return _env().from_string(source)


@functools.cache
def _compiled_expression(expr: str) -> TemplateExpression:
    return _env().compile_expression(expr, undefined_to_none=False)


def resolve_vars(values: dict, context: dict, passes: int = 5) -> dict:
    """Expand ``{{ ... }}`` inside variable VALUES, the way Ansible does before templating.

    Ansible resolves a variable's value recursively, so a role default like
    ``k8s_zot_node: "{{ k8s_primary_node }}"`` reaches a manifest already expanded, and a
    value can name another templated value in turn, so one substitution is not enough. Loading the YAML raw expands nothing, and the literal
    braces survive into the rendered manifest, where ``{`` opens a flow mapping and the document
    fails to parse. That surfaces as "invalid YAML" pointing at a perfectly good template, which
    is precisely the diagnosis this guard exists to give correctly.

    Bounded rather than looped-to-fixpoint so a self-referential value fails the render with a
    recursion the operator can see, instead of hanging CI.

    An undefined name inside a value raises, in text and as the whole value alike.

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
                value = _compiled_expression(pure.group("expr"))(**ctx)
                if isinstance(value, StrictUndefined):
                    value._fail_with_undefined_error()
                if isinstance(value, str):
                    return pad_to_source_newlines(node, value)
                return value
            return pad_to_source_newlines(node, _compiled_template(node).render(ctx))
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
