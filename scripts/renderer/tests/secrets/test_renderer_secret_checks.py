"""The five secret rules over small fixtures (target slice R2).

Each rule has an `_is_clean` and `_is_flagged` pair here. Rule 5 reads role defaults and vars
files, so its fixtures are small roles under `tmp_path`. The checks against the real tree are
in `test_renderer_secret_checks_tree.py`.

Run: uv run pytest scripts/renderer/tests/secrets/test_renderer_secret_checks.py
"""

import pytest

from renderer.renderer_lib.cluster import RenderedTag
from renderer.renderer_lib.placeholders import apply_placeholders, sentinel
from renderer.renderer_lib.secret_checks import (
    CONFINED_TO_SECRET,
    KNOWN_KEY,
    NO_BARE_DOLLAR_BRACE,
    NO_SECRET_IN_VARS,
    NO_SOPS_MANIFEST_KEY,
    SOPS_MANIFEST_KEYS,
    output_members,
    output_violations,
    var_violations,
)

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


# -- rule 5: role defaults and inventory ---------------------------------------------------


def _var_violations(tmp_path, defaults: str) -> list[tuple[str, str, str, str]]:
    """`(rule, tag, site, key)` of each rule 5 violation over one fixture role's defaults."""
    role = tmp_path / "roles" / "fixture"
    (role / "defaults").mkdir(parents=True)
    (role / "defaults" / "main.yml").write_text(defaults)
    found = var_violations(FIXTURE_KEYS, [role / "defaults" / "main.yml"], tmp_path)
    return [(v.rule, v.tag, v.site, v.key) for v in found]


def test_a_role_default_naming_no_key_is_clean(tmp_path):
    defaults = "x: \"https://a.{{ other }}\"\ny: \"{{ lookup('vars', 'other') }}\"\n"
    assert _var_violations(tmp_path, defaults) == []


@pytest.mark.parametrize(
    ("defaults", "site", "key"),
    [
        ('x: "https://a.{{ fixture_key }}"\n', "x: named in a vars file", KEY),
        (
            "x: \"{{ lookup('vars', 'fixture_key') }}\"\n",
            "x: vars lookup in a vars file",
            KEY,
        ),
        (
            "x: \"{{ lookup('vars', name) }}\"\n",
            "x: non-literal vars lookup in a vars file",
            "name",
        ),
    ],
)
def test_a_role_default_naming_a_key_is_flagged(tmp_path, defaults, site, key):
    assert _var_violations(tmp_path, defaults) == [
        (NO_SECRET_IN_VARS, "fixture", site, key)
    ]
