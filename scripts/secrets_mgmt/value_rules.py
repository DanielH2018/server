"""Which values a secret's file can carry to every reader.

`refusals` is the one question, asked before `secret.py set` writes a file. Each line it
returns names the secret and never the value.
"""

import re

from lib.plain_scalar import refused as standalone_refused
from secrets_mgmt.cluster_use import ClusterUse, Placement

# What a dotenv cannot carry to a host.
_DOTENV_FORBIDS = (
    ("a carriage return", lambda v: "\r" in v),
    (
        "a backslash followed by `n`, which SOPS reads back from a dotenv as a line break",
        lambda v: "\\n" in v,
    ),
)
# What Flux's substitution cannot carry into a manifest. `{{` opens a second Go template action
# in Authelia's config; one `{` passes.
_SUBSTITUTION_FORBIDS = (
    ("a newline", lambda v: "\n" in v or "\r" in v),
    ("a double quote", lambda v: '"' in v),
    ("a backslash", lambda v: "\\" in v),
    (
        "a control character",
        lambda v: any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in v),
    ),
    # A line break Unicode defines beyond \n and \r. U+0085 is a C1 control and caught above.
    ("a Unicode line break", lambda v: "\u2028" in v or "\u2029" in v),
    ("the run `{{`", lambda v: "{{" in v),
)

# The hashing block in authelia's configuration.yml.j2 states the same parameters.
ARGON2_PARAMETERS = {"memory": 65536, "iterations": 3, "parallelism": 4}

# A 16-byte salt is 22 base64 characters and a 32-byte key 43.
ARGON2_DIGEST = re.compile(
    r"\$argon2id\$v=19\$m={memory},t={iterations},p={parallelism}".format(
        **ARGON2_PARAMETERS
    )
    + r"\$[A-Za-z0-9+/]{22}\$[A-Za-z0-9+/]{43}"
)
# The mosquitto builder prepends each user's name, so each hash is stored without one.
MOSQUITTO_HASHES = ("mqtt_password_hash", "mqtt_agent_password_hash")


def refusals(name: str, value: str, whole: bool, use: ClusterUse) -> list[str]:
    """Why no file of `name` can carry `value` to every reader; empty when one can.

    Args:
        name: The secret's name.
        value: Its value.
        whole: Whether its file has the binary format, which carries any text but an empty one.
        use: What the cluster render does with the secrets.
    """
    if not value:
        return [f"{name}: empty, and SOPS leaves an empty value unencrypted"]
    if "-----BEGIN " in value and "-----END " not in value:
        return [
            f"{name}: a key block with a beginning and no end; a paste at the prompt keeps one "
            "line, so send the key from its file with `< <file>`"
        ]
    if whole:
        return []
    substituted = name in use.keys
    forbids = _SUBSTITUTION_FORBIDS if substituted else _DOTENV_FORBIDS
    out = [f"{name}: holds {what}" for what, hit in forbids if hit(value)]
    if not substituted:
        return out
    if name in use.standalone and standalone_refused(value):
        out.append(
            f"{name}: stands alone in a field, and Flux would read its text as something "
            "other than a string"
        )
    for placement in use.placements:
        if name in placement.keys:
            out += placement_problems(name, value, placement)
            out += url_problems(name, value, placement)
    return out + _shape_problems(name, value)


def placement_problems(name: str, value: str, placement: Placement) -> list[str]:
    """How Flux would publish `placement`'s resource wrong with `value` in it."""
    from renderer.renderer_lib.flux_substitution import breakages

    where = placement.where
    fields = breakages(placement.document, name, value)
    if fields is None:
        return [f"{name}: Flux's build of {where} fails on it"]
    return [
        f"{name}: Flux would publish {field} of {where} changed" for field in fields
    ]


# DECIDED: a reference sits inside a URL when a `scheme://` precedes it in the same run of
# text, up to whitespace or a quote. A value there that holds a URL-reserved character is
# refused, not percent-encoded and not left to a doc: the operator's ruling of 2026-12-17.
_URL = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s\"'<>]*")
URL_RESERVED = "@:/?#%"
QUERY_RESERVED = "&=+"


def url_reserved(name: str, document: object) -> str:
    """The characters `name`'s value may not hold because `document` places it inside a URL.

    After its URL's `?` it sits in the query string, where `QUERY_RESERVED` breaks it as well
    as `URL_RESERVED`.
    """
    from renderer.renderer_lib.placeholders import references, strings

    reserved = ""
    for string in strings(document):
        for url in _URL.findall(string):
            if name in references(url.partition("?")[2]):
                return URL_RESERVED + QUERY_RESERVED
            if name in references(url):
                reserved = URL_RESERVED
    return reserved


def url_problems(name: str, value: str, placement: Placement) -> list[str]:
    """Why the app would misread a URL of `placement`'s resource with `value` in it.

    The app, not Flux, parses the URL, so Flux publishes such a value whole.
    """
    reserved = url_reserved(name, placement.document)
    if not any(char in value for char in reserved):
        return []
    return [
        f"{name}: sits inside a URL in {placement.where} and holds one of "
        f"`{' '.join(reserved)}`, which the app reads as the URL's own syntax; rotate it to "
        "a value without them"
    ]


def _shape_problems(name: str, value: str) -> list[str]:
    """Why the one app that reads `value` would refuse its shape."""
    if name.endswith("_argon2") and not ARGON2_DIGEST.fullmatch(value):
        return [
            f"{name}: not an argon2id digest with Authelia's parameters and lengths; mint it "
            "again with the procedure in docs/deploy/secret-rotation.md"
        ]
    if name in MOSQUITTO_HASHES and ":" in value:
        return [
            f"{name}: holds a `:`, so it is a whole mosquitto_passwd line; store only the "
            "part after the first `:`"
        ]
    return []
