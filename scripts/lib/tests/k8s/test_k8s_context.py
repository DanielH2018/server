#!/usr/bin/env python3
"""Ansible's variable semantics as the k8s render guard reproduces them.

`resolve_vars` expands `{{ ... }}` inside a variable's VALUE the way Ansible does before
templating; getting that wrong leaves literal braces in a manifest, which reads as "invalid
YAML" pointing at a perfectly good template.

Run: uv run pytest scripts/lib/tests/k8s/test_k8s_context.py
"""

import jinja2
import pytest

from lib.k8s_context import resolve_vars
from lib.render_guard import StrictChainableUndefined


def test_resolve_vars_expands_through_a_list_of_dicts():
    """An expression inside a list of mappings: the nesting is two levels, not one."""
    resolved = resolve_vars(
        {"mods": [{"name": "a.py", "src": "{{ root }}/a.py"}]}, {"root": "/srv"}
    )
    assert resolved["mods"] == [{"name": "a.py", "src": "/srv/a.py"}]


def test_resolve_vars_leaves_a_brace_free_value_alone():
    """A walk that stringified as it went would turn every int and bool into text."""
    values = {"ports": [80, 443], "on": True, "names": ["homelab"], "nested": {"n": 1}}
    assert resolve_vars(dict(values), {}) == values


def test_resolve_vars_bool_filter_reads_the_string_false_as_false():
    assert resolve_vars({"flag": "{{ raw | bool }}"}, {"raw": "false"})["flag"] is False


def test_resolve_vars_by_default_renders_an_undefined_name_as_stub_or_none_is_clean():
    resolved = resolve_vars({"text": "a-{{ nope }}", "alias": "{{ nope }}"}, {})
    assert resolved == {"text": "a-STUB", "alias": None}


@pytest.mark.parametrize("value", ["a-{{ nope }}", "{{ nope }}"])
def test_resolve_vars_under_a_strict_class_raises_on_an_undefined_name_is_flagged(
    value,
):
    with pytest.raises(jinja2.UndefinedError, match="nope"):
        resolve_vars({"v": value}, {}, undefined_cls=StrictChainableUndefined)


# ansible-core resolves a var through `AnsibleEnvironment`, whose `keep_trailing_newline` is
# False, then pads the result as `TemplateEngine._post_render_mutation` does: newlines are added
# only until it ends in as many as the source. `resolve_vars` renders through `make_env`, which
# keeps the source's last newline, so a render that already ends in one gains a second.
#
# Each value has text around its expression. Without that text `_PURE_TEMPLATE` matches, and
# the value is evaluated as an expression and never reaches `keep_trailing_newline`.


# Each expected value is what ansible-core 2.22's `Templar` returned for `{{ y }}` with the
# source held in `y`.
@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("p {{ x }}\n", "p a\n", id="one-newline"),
        # A fix that rstrips the render and appends one newline passes the case above and
        # fails this one; padding up to the source's count passes both.
        pytest.param("p {{ x }}\n\n", "p a\n\n", id="two-newlines"),
    ],
)
def test_resolve_vars_ends_a_value_whose_render_ends_in_a_newline_as_ansible_core_does(
    source, expected
):
    assert resolve_vars({"y": source}, {"x": "a\n"})["y"] == expected


@pytest.mark.parametrize(
    ("source", "x", "expected"),
    [
        # Jinja drops the one trailing newline before parsing, so this is still a single
        # expression, and Ansible pads its string result back to the source's newline.
        pytest.param("{{ x }}\n", "a", "a\n", id="one-newline-after-a-bare-expression"),
        pytest.param(
            "{{ x }}\n\n", "a\n", "a\n\n", id="two-newlines-after-a-bare-expression"
        ),
        # Text around the expression makes the value text rather than the expression's type.
        pytest.param(" {{ x }} ", "a", " a ", id="spaces-around-a-bare-expression"),
        pytest.param("\n{{ x }}", "a", "\na", id="newline-before-a-bare-expression"),
        pytest.param("{{ x }}\n", [1, 2], [1, 2], id="list-keeps-its-type"),
    ],
)
def test_resolve_vars_resolves_a_whole_value_expression_as_ansible_core_does(
    source, x, expected
):
    resolved = resolve_vars({"y": source}, {"x": x})["y"]
    assert (resolved, type(resolved)) == (expected, type(expected))


def test_resolve_vars_reads_a_default_through_dirname_and_basename():
    """k3s's `k3s_host_coredns_tarball` is a `dirname`; it rendered as STUB before."""
    raw = {
        "bin": "/usr/local/lib/coredns/1.14.7/coredns",
        "tarball": "{{ bin | dirname }}/coredns.tgz",
        "name": "{{ bin | basename }}",
    }
    out = resolve_vars(raw, raw)
    assert out["tarball"] == "/usr/local/lib/coredns/1.14.7/coredns.tgz"
    assert out["name"] == "coredns"


def test_resolve_vars_reads_a_default_through_the_search_test():
    """netpol-baseline drops `cloudflare_ips`' IPv6 half with `reject('search', ':')`."""
    raw = {
        "cidrs": ["104.16.0.0/13", "2400:cb00::/32"],
        "v4": "{{ cidrs | reject('search', ':') | list }}",
    }
    assert resolve_vars(raw, raw, undefined_cls=StrictChainableUndefined)["v4"] == [
        "104.16.0.0/13"
    ]


def test_resolve_vars_keeps_each_undefined_class_for_a_string_both_have_compiled():
    value = {"v": "{{ missing_for_both_classes }}-tail"}
    assert resolve_vars(value, {}) == {"v": "STUB-tail"}
    with pytest.raises(jinja2.UndefinedError):
        resolve_vars(value, {}, undefined_cls=StrictChainableUndefined)
