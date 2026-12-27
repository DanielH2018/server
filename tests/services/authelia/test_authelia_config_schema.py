"""Authelia's rendered configuration carries no key the pinned release does not know.

Authelia refuses to START on an unrecognised configuration key, and the portal rolls under
`Recreate` in front of most public routes, so the old pod is already gone when the new one
exits. The render parses a bad key as sound YAML, and a dry run validates the Secret without
looking inside `stringData`. Authelia publishes a JSON Schema of its configuration per minor
release, with `additionalProperties: false` throughout. It is vendored under
`scripts/validate/schemas/authelia.com/`; refresh it with
`uv run python scripts/validate/refresh_vendored_schemas.py`.

Unknown keys are asserted across the whole document, values only under
`authentication_backend.file.password` and `notifier`. The schema is stricter than the parser on
values: it refuses the `STUB` stand-ins for the OIDC client secret and the JWKS key, and a
`notifier.smtp.sender` its own `oneOf` matches under both branches.

The password block gets the value check because the parser accepts the legacy spelling
`algorithm: argon2id` with flat parameters and multiplies `memory` by 1024, so `memory: 65536`
becomes 64 GiB. Only a new digest uses the parameters, so a login never shows it.
"""

import copy
import json
import re

import jsonschema
import pytest
from _helpers import REPO, image_tag
from _authelia_render import authelia_doc, config, pod_spec, raw_config
from lib import yaml_fast
from lib.json_types import as_object

SCHEMA_MINOR = "v4.39"
SCHEMA_PATH = (
    REPO / f"scripts/validate/schemas/authelia.com/configuration_{SCHEMA_MINOR}.json"
)
AUTHELIA_DEFAULTS = REPO / "k8s/roles/authelia/defaults/main.yml"

# A schema that downloaded as an error page, or lost its `$defs`, would leave every check passing on
# nothing.
REQUIRED_DEFS = frozenset(
    {"Configuration", "WebAuthn", "NotifierSMTP", "Session", "SessionRedis"}
)


@pytest.fixture(scope="module")
def schema():
    return json.loads(SCHEMA_PATH.read_text())


@pytest.fixture(scope="module")
def validator(schema):
    return jsonschema.Draft202012Validator(schema)


@pytest.fixture(scope="module")
def rendered_config():
    return config()


def _walk(error):
    """Every error in the tree, including those nested under a `oneOf`/`anyOf` branch."""
    yield error
    for sub in error.context or ():
        yield from _walk(sub)


def unknown_config_keys(document, validator):
    """The paths of every key the schema does not declare. Empty when the config is clean."""
    found = []
    for error in validator.iter_errors(document):
        for sub in _walk(error):
            if sub.validator == "additionalProperties":
                found.append(("/".join(str(p) for p in sub.absolute_path), sub.message))
    return found


def test_a_config_with_no_unknown_keys_is_clean(rendered_config, validator):
    assert unknown_config_keys(rendered_config, validator) == []


def test_the_smtp_key_that_caused_1464_is_flagged(rendered_config, validator):
    """The literal `disable_startup_check` key, two levels down under `notifier.smtp`."""
    bad = copy.deepcopy(rendered_config)
    bad["notifier"]["smtp"]["disable_startup_check"] = True
    paths = [path for path, _msg in unknown_config_keys(bad, validator)]
    assert "notifier/smtp" in paths, paths


PASSWORD_PATH = ("authentication_backend", "file", "password")


# The schema's `oneOf` admits `Name <addr>` under both branches and counts that a failure; the
# parser accepts it.
SENDER_PATH = ("notifier", "smtp", "sender")


def rejected_values(document, validator, under):
    """The schema's complaints about values under `under`, minus the sender `oneOf` quirk."""
    found = []
    for error in validator.iter_errors(document):
        for sub in _walk(error):
            path = tuple(str(p) for p in sub.absolute_path)
            quirk = (
                path == SENDER_PATH
                and sub.validator == "oneOf"
                and "is valid under each of" in sub.message
            )
            if path[: len(under)] == under and not quirk:
                found.append(("/".join(path), sub.message))
    return found


def test_the_canonical_password_block_is_clean(rendered_config, validator):
    assert rejected_values(rendered_config, validator, PASSWORD_PATH) == []


def test_the_legacy_argon2id_spelling_is_flagged(rendered_config, validator):
    """The legacy `argon2id` value, which the parser aliases and reinterprets."""
    bad = copy.deepcopy(rendered_config)
    bad["authentication_backend"]["file"]["password"]["algorithm"] = "argon2id"
    paths = [path for path, _msg in rejected_values(bad, validator, PASSWORD_PATH)]
    assert "authentication_backend/file/password/algorithm" in paths, paths


# No boot-level rehearsal covers the SMTP branch.
NOTIFIER_PATH = ("notifier",)


def test_the_rendered_notifier_values_are_clean(rendered_config, validator):
    assert rejected_values(rendered_config, validator, NOTIFIER_PATH) == []


def test_an_smtp_address_with_a_foreign_scheme_is_flagged(rendered_config, validator):
    bad = copy.deepcopy(rendered_config)
    bad["notifier"]["smtp"]["address"] = "http://smtp.gmail.com:465"
    paths = [path for path, _msg in rejected_values(bad, validator, NOTIFIER_PATH)]
    assert "notifier/smtp/address" in paths, paths


@pytest.mark.parametrize("definition", sorted(REQUIRED_DEFS))
def test_each_section_refuses_keys_it_does_not_declare(schema, definition):
    """Without `additionalProperties: false` every check above passes on any key."""
    assert schema["$defs"][definition].get("additionalProperties") is False


def test_the_vendored_schema_matches_the_pinned_image():
    """A schema from another minor accepts keys the running binary rejects, or the reverse."""
    defaults: dict = as_object(
        yaml_fast.safe_load(AUTHELIA_DEFAULTS.read_text()), "defaults/main.yml"
    )
    image = defaults["authelia_k8s_image"]
    tag = image_tag(image)
    major, minor = tag.split(".")[:2]
    assert f"v{major}.{minor}" == SCHEMA_MINOR, (
        f"{image} is a {major}.{minor} release but the vendored schema is {SCHEMA_MINOR}. "
        f"Bump AUTHELIA_SCHEMA_MINOR in scripts/validate/refresh_vendored_schemas.py, re-run it, "
        f"and update SCHEMA_MINOR here"
    )


# The key's path in the expression, the Deployment's mount and the filter variable must agree, and
# the file must hold no other template action.

_JWK_EXPRESSION = re.compile(
    r'(?P<lead>[ \t\n]*)\{\{- secret "(?P<path>[^"]+)" \| nindent (?P<n>\d+) \}\}'
)
_FIXTURE_PEM = (
    "-----BEGIN FIXTURE KEY-----\n"
    "Zml4dHVyZSBsaW5lIG9uZQ==\n"
    "fixture+line/two==\n"
    "-----END FIXTURE KEY-----\n"
)


def _resolve_jwk_expression(raw: str, pem: str) -> str:
    """`raw` with its jwks expression replaced as Authelia's template filter would."""
    match = _JWK_EXPRESSION.search(raw)
    assert match, "the rendered config holds no jwks `secret` expression"
    padding = " " * int(match["n"])
    value = pem.rstrip("\n")
    indented = "\n" + padding + value.replace("\n", "\n" + padding)
    # `{{-` deletes the whitespace before the action, back to the block scalar's `|`.
    return raw[: match.start()] + indented + raw[match.end() :]


def test_the_filter_expression_reads_the_mounted_key():
    match = _JWK_EXPRESSION.search(raw_config())
    assert match, "the rendered config holds no jwks `secret` expression"
    pod = pod_spec()
    (container,) = [c for c in pod["containers"] if c["name"] == "authelia"]
    env = {e["name"]: e.get("value") for e in container["env"]}
    assert env["X_AUTHELIA_CONFIG_FILTERS"] == "template"
    (volume,) = [
        v
        for v in pod["volumes"]
        if v.get("secret", {}).get("secretName") == "authelia-oidc-jwk"
    ]
    (mount,) = [m for m in container["volumeMounts"] if m["name"] == volume["name"]]
    assert mount.get("readOnly") is True
    secret = authelia_doc("Secret", "authelia-oidc-jwk")
    (key,) = secret["stringData"]
    assert match["path"] == f"{mount['mountPath']}/{key}"


def test_the_config_holds_no_template_action_but_the_jwks_expression():
    raw = raw_config()
    assert raw.count("{{") == 1
    assert len(_JWK_EXPRESSION.findall(raw)) == 1


def test_the_resolved_expression_yields_the_key_byte_for_byte():
    resolved: dict = as_object(
        yaml_fast.safe_load(_resolve_jwk_expression(raw_config(), _FIXTURE_PEM)),
        "configuration.yml",
    )
    (jwk,) = resolved["identity_providers"]["oidc"]["jwks"]
    assert jwk["key"] == _FIXTURE_PEM
    assert jwk["algorithm"] == "RS256"
