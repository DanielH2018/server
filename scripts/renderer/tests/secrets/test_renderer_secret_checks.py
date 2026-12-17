"""The five secret rules over small fixtures, and `PASSTHROUGH_FILTERS` (target slice R2).

Each rule has an `_is_clean` and `_is_flagged` pair here. The checks against the real tree are
in `test_renderer_secret_checks_tree.py`.

The membership test calls a filter as a template does, once with the sentinel `r2-sentinel`
for the secret key and once with `a.b-c.example`. The first output, serialised as JSON, must
hold the sentinel, and replacing the sentinel there with `a.b-c.example` must give the second
output exactly. `PASSTHROUGH_FILTERS` is empty, so a fixture filter is the test's only subject
until a repo filter joins the set.

Run: uv run pytest scripts/renderer/tests/secrets/test_renderer_secret_checks.py
"""

import json
from collections.abc import Callable

import pytest
from _template_scan import scan_template

from renderer.renderer_lib.cluster import RenderedTag
from renderer.renderer_lib.jinja_aliases import UNFOLLOWED
from renderer.renderer_lib.jinja_uses import Use
from renderer.renderer_lib.placeholders import apply_placeholders, sentinel
from renderer.renderer_lib.secret_checks import (
    CONFINED_TO_SECRET,
    KNOWN_KEY,
    NO_BARE_DOLLAR_BRACE,
    NO_SOPS_MANIFEST_KEY,
    PASSTHROUGH_FILTERS,
    RULE5_FLOOR,
    SOPS_MANIFEST_KEYS,
    NamedUse,
    Rule5,
    output_members,
    output_violations,
    rule5_members,
)

SENTINEL = "r2-sentinel"
OTHER = "a.b-c.example"

# Each `PASSTHROUGH_FILTERS` member mapped to every call shape the templates write, each a
# function of the secret key. Empty while the set is: a member added without its calls here
# fails `test_every_member_has_its_template_calls`.
CALLS: dict[str, list[Callable[[str], object]]] = {}


def check_membership(call):
    """Raise AssertionError unless `call(key)` places `key` into its output unchanged."""
    with_sentinel = json.dumps(call(SENTINEL))
    assert SENTINEL in with_sentinel, (
        f"the output {with_sentinel} does not hold the sentinel {SENTINEL!r}"
    )
    replaced = with_sentinel.replace(SENTINEL, OTHER)
    expected = json.dumps(call(OTHER))
    assert replaced == expected, (
        f"replacing the sentinel gives {replaced}, but the call with {OTHER!r} gives {expected}"
    )


def test_every_member_has_its_template_calls():
    assert set(CALLS) == PASSTHROUGH_FILTERS
    for name, calls in CALLS.items():
        assert calls, f"{name} names no call shape"
        for call in calls:
            check_membership(call)


def test_membership_of_an_interpolating_filter_is_clean():
    def fixture_filter(entries, name, domain):
        return f"https://{name}.{domain}/"

    check_membership(lambda key: fixture_filter([], "headlamp", key))


@pytest.mark.parametrize(
    ("transform", "message"),
    [
        (str.upper, "does not hold the sentinel"),
        (lambda key: key.replace(".", "-"), "replacing the sentinel gives"),
    ],
)
def test_membership_of_a_transforming_filter_is_flagged(transform, message):
    def fixture_filter(entries, name, domain):
        return f"https://{name}.{transform(domain)}/"

    with pytest.raises(AssertionError, match=message):
        check_membership(lambda key: fixture_filter([], "headlamp", key))


# -- the five rules, each over a small fixture --------------------------------------------

KEY, SOPS_KEY = "fixture_key", "pi_peer_backup_ssh_key"
FIXTURE_KEYS = [KEY, SOPS_KEY, "email", "longhorn_b2_bucket", "r2_bucket"]
SECRET_DOC = (
    "apiVersion: v1\nkind: Secret\nmetadata:\n  name: s\nstringData:\n  v: {}\n"
)
CONFIGMAP_DOC = (
    "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: c\ndata:\n  v: {}\n"
)


def _render(text: str):
    return apply_placeholders([RenderedTag("t", {"f.yaml": text})], FIXTURE_KEYS)


def _rules_1_to_4(text: str) -> list[tuple[str, str, str]]:
    """`(rule, site, key)` of each rule 1 to 4 breach in a one-file fixture render."""
    return [
        (v.rule, v.site, v.key) for v in output_violations(_render(text), FIXTURE_KEYS)
    ]


def test_known_key_is_clean():
    assert _rules_1_to_4(SECRET_DOC.format(sentinel(KEY))) == []


def test_known_key_is_flagged():
    render = _render(SECRET_DOC.format(sentinel(KEY)))
    # Added after the passes, so no escape reaches it.
    render.tags[0].files["f.yaml"] += "  w: ${not_a_key}\n"
    found = [(v.rule, v.key) for v in output_violations(render, FIXTURE_KEYS)]
    assert (KNOWN_KEY, "not_a_key") in found


def test_no_bare_dollar_brace_is_clean():
    # Pass 2 escapes the shell `${HOME}` in a directory that substitutes.
    assert _rules_1_to_4(SECRET_DOC.format(sentinel(KEY)) + "  w: ${HOME}\n") == []


def test_no_bare_dollar_brace_is_flagged():
    # A shell `${HOME}` that missed the escape, a known key whose sentinel never reached this
    # directory, and a sentinel fragment a transform left behind.
    render = _render(SECRET_DOC.format(sentinel(KEY)))
    render.tags[0].files["f.yaml"] += (
        "  u: ${HOME}\n  w: ${email}\n  x: homelab_secret__fixture_key__end\n"
    )
    found = {(v.rule, v.key) for v in output_violations(render, FIXTURE_KEYS)}
    assert found == {
        (KNOWN_KEY, "HOME"),
        (NO_BARE_DOLLAR_BRACE, "HOME"),
        (NO_BARE_DOLLAR_BRACE, "email"),
        (NO_BARE_DOLLAR_BRACE, "sentinel"),
    }


def test_confined_to_secret_is_clean():
    text = (
        CONFIGMAP_DOC.format(sentinel("email"))
        + "---\n"
        + SECRET_DOC.format(sentinel(KEY))
    )
    assert _rules_1_to_4(text) == []


def test_confined_to_secret_is_flagged():
    assert _rules_1_to_4(CONFIGMAP_DOC.format(sentinel(KEY))) == [
        (CONFINED_TO_SECRET, "ConfigMap/c", KEY)
    ]


def _target_doc(url: str) -> str:
    return (
        "apiVersion: longhorn.io/v1beta2\nkind: BackupTarget\nmetadata:\n  name: default\n"
        f"spec:\n  backupTargetURL: {url}\n"
    )


def test_a_kind_exempt_placeholder_in_its_kind_is_clean():
    # H1.7b: the bucket placeholder sits in a BackupTarget's URL and nowhere else.
    assert _rules_1_to_4(_target_doc(f"s3://{sentinel('r2_bucket')}@auto/l")) == []


def test_the_b2_bucket_placeholder_in_a_backup_target_is_flagged():
    # B2's bucket is plaintext inventory, so its SOPS key has no exemption left.
    found = _rules_1_to_4(_target_doc(f"s3://{sentinel('longhorn_b2_bucket')}@us/l"))
    assert found == [(CONFINED_TO_SECRET, "BackupTarget/default", "longhorn_b2_bucket")]


def test_a_kind_exempt_placeholder_outside_its_kind_is_flagged():
    configmap = CONFIGMAP_DOC.format(sentinel("r2_bucket"))
    assert _rules_1_to_4(configmap) == [
        (CONFINED_TO_SECRET, "ConfigMap/c", "r2_bucket")
    ]


def test_another_key_in_a_backup_target_is_flagged():
    # The pair names the key as well as the kind: the exemption does not cover every key.
    found = _rules_1_to_4(_target_doc(f"s3://{sentinel(KEY)}@auto/longhorn"))
    assert found == [(CONFINED_TO_SECRET, "BackupTarget/default", KEY)]


def test_no_sops_manifest_key_is_clean():
    assert _rules_1_to_4(SECRET_DOC.format(f'"{sentinel(KEY)}"')) == []


def test_no_sops_manifest_key_is_flagged():
    assert _rules_1_to_4(SECRET_DOC.format(sentinel(SOPS_KEY))) == [
        (NO_SOPS_MANIFEST_KEY, "Secret/s", SOPS_KEY)
    ]


def _refused(source: str, **kwargs) -> list[tuple[str, str]]:
    """`(key, form)` of each use rule 5 refuses in a fixture template."""
    scan = scan_template(source, frozenset(FIXTURE_KEYS), **kwargs)
    return [(use.key, use.forms[-1]) for use in scan.uses if use.refused]


@pytest.mark.parametrize(
    "source",
    [
        "{{ fixture_key }}",
        "{{ fixture_key | default('') }}",
        "{{ ('x' ~ fixture_key) | to_json }}",
        "{% if fixture_key is defined %}x{% endif %}",
        "{% if fixture_key is not defined %}x{% endif %}",
        "{{ fixture_key | indent(4) }}",
        "{{ pi_peer_backup_ssh_key | to_json }}",
        "{% for h in [('a.' ~ email, 1)] + ([('b.' ~ email, 2)] if x else []) %}"
        "{% endfor %}",
        "{% filter indent(4) %}{{ fixture_key }}{% endfilter %}",
        "{% set x %}{{ fixture_key }}{% endset %}",
        # Each shape used bare.
        "{% set x %}{{ fixture_key }}{% endset %}{{ x }}",
        "{% macro m() %}{{ fixture_key }}{% endmacro %}{{ m() }}",
    ],
)
def test_no_secret_expression_is_clean(source):
    assert _refused(source) == []


@pytest.mark.parametrize(
    ("source", "form"),
    [
        ("{{ (fixture_key | string).split(':', 1) | last }}", "filter string"),
        ("{{ fixture_key.split(':') }}", "attribute"),
        ("{{ fixture_key[1:] }}", "subscript"),
        ("{{ fixture_key | trim }}", "filter trim"),
        ("{{ fixture_key | upper }}", "filter upper"),
        ("{{ fixture_key | b64encode }}", "filter b64encode"),
        ("{% if fixture_key %}x{% endif %}", "truthiness test in an if"),
        ("{% if fixture_key | default('') %}x{% endif %}", "truthiness test in an if"),
        ("{% if fixture_key | length %}x{% endif %}", "filter length"),
        ("{% if fixture_key == 'x' %}x{% endif %}", "comparison"),
        ("{{ pi_peer_backup_ssh_key | indent(4) }}", "filter indent"),
        # A block filter applies to the text its body writes.
        ("{% filter trim %}{{ fixture_key }}{% endfilter %}", "block filter trim"),
        ("{% filter lower %}{{ fixture_key }}{% endfilter %}", "block filter lower"),
        ("{% set x | trim %}{{ fixture_key }}{% endset %}", "block filter trim"),
        (
            "{% filter indent(4) %}{{ pi_peer_backup_ssh_key }}{% endfilter %}",
            "block filter indent",
        ),
        # A block filter around a macro argument, a binding or a loop.
        (
            "{% macro m(v) %}{{ v }}{% endmacro %}"
            "{% filter trim %}{{ m(fixture_key) }}{% endfilter %}",
            "block filter trim",
        ),
        (
            "{% filter trim %}{% set x = fixture_key %}{{ x }}{% endfilter %}",
            "block filter trim",
        ),
        (
            "{% filter trim %}{% for c in fixture_key %}{{ c }}{% endfor %}{% endfilter %}",
            "block filter trim",
        ),
        # A filter where a captured block or a macro is used.
        ("{% set x %}{{ fixture_key }}{% endset %}{{ x | trim }}", "filter trim"),
        (
            "{% macro m() %}{{ fixture_key }}{% endmacro %}{{ m() | trim }}",
            "filter trim",
        ),
    ],
)
def test_no_secret_expression_is_flagged(source, form):
    (refused,) = _refused(source)
    assert refused[1] == form


@pytest.mark.parametrize(
    ("source", "construct"),
    [
        ("{% include 'b.j2' %}", "{% include %}"),
        ("{% import 'b.j2' as b %}{{ b.m() }}", "{% import %}"),
        ("{% from 'b.j2' import m %}{{ m() }}", "{% from %}"),
        (
            "{% extends 'b.j2' %}{% block body %}{{ fixture_key }}{% endblock %}",
            "{% extends %}",
        ),
        (
            "{% macro m() %}{{ caller() }}{% endmacro %}"
            "{% call m() %}{{ fixture_key }}{% endcall %}",
            "{% call %}",
        ),
        ("{{ lookup('template', 'b.j2') }}", "lookup('template')"),
    ],
)
def test_a_construct_that_reads_another_body_is_flagged(source, construct):
    assert (construct, UNFOLLOWED) in _refused(source)


def test_a_macro_of_the_templates_own_and_a_file_lookup_are_clean():
    source = "{% macro m() %}{{ fixture_key }}{% endmacro %}{{ m() }}"
    assert _refused(source + "{{ lookup('file', 'f.txt') }}") == []


def test_named_members_and_the_floor_found_are_clean():
    member = NamedUse("t.j2", KEY, "filter default", 1)
    use = Use(KEY, ("filter default", "output"), False)
    result = Rule5(naming=["t.j2"] * RULE5_FLOOR, accepted=[("t.j2", use)])
    assert rule5_members(result, (member,)) == []


def test_a_rule5_result_under_the_floor_is_flagged():
    result = Rule5(naming=["t.j2"] * (RULE5_FLOOR - 1))
    (problem,) = rule5_members(result, ())
    assert f"{RULE5_FLOOR - 1} templates name a secret key, under the floor" in problem


def test_a_rule5_result_missing_a_named_use_is_flagged():
    member = NamedUse("t.j2", KEY, "filter default", 1)
    use = Use(KEY, ("output",), False)
    result = Rule5(naming=["t.j2"] * RULE5_FLOOR, accepted=[("t.j2", use)])
    (problem,) = rule5_members(result, (member,))
    assert (
        f"named member gone: 1 accepted uses of {KEY} through filter default" in problem
    )


def test_every_sops_manifest_key_in_the_secrets_file_is_clean():
    render = _render(SECRET_DOC.format(sentinel(KEY)))
    assert output_members(render, [*FIXTURE_KEYS, *SOPS_MANIFEST_KEYS]) == []


def test_a_sops_manifest_key_absent_from_the_secrets_file_is_flagged():
    render = _render(SECRET_DOC.format(sentinel(KEY)))
    absent = sorted(SOPS_MANIFEST_KEYS - set(FIXTURE_KEYS))
    assert output_members(render, FIXTURE_KEYS) == [
        f"no-sops-manifest-key: {k} is in SOPS_MANIFEST_KEYS and not in "
        "secrets/secrets.yml"
        for k in absent
    ]


def test_a_key_passed_to_a_filter_outside_the_set_is_flagged():
    source = "{{ entries | fixture_href('x', email) }}"
    assert _refused(source) == [("email", "argument to fixture_href")]


def test_a_key_passed_to_a_filter_in_a_fixture_set_is_clean():
    source = "{{ entries | fixture_href('x', email) }}"
    passthrough = PASSTHROUGH_FILTERS | {"fixture_href"}
    assert _refused(source, passthrough=passthrough) == []


def test_a_non_literal_vars_lookup_used_bare_is_clean():
    assert _refused("{{ lookup('vars', check.token) }}") == []


def test_a_non_literal_vars_lookup_transformed_is_flagged():
    assert _refused("{{ lookup('vars', check.token) | trim }}") == [
        ("lookup('vars', check.token)", "filter trim")
    ]


def test_a_literal_vars_lookup_transformed_is_flagged_as_its_key():
    assert _refused("{{ lookup('vars', 'fixture_key') | trim }}") == [
        (KEY, "filter trim")
    ]
