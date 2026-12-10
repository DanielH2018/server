"""`refused_uses` refuses a secret anywhere but the positions that ship it unchanged.

`test_builder_secret_ref.py` holds the runtime half, what `SecretRef` itself raises on, and
`test_builder_secret_uses_properties.py` generates the routes a secret takes to a refused
position.

Run: uv run pytest scripts/renderer/tests/builder/test_builder_secret_uses.py
"""

import ast

import pytest

from lib.repo_paths import BUILDER_FILE, K8S_ROLES, REPO, builder_defines
from lib.tag_kinds import TAG_KINDS
from renderer.builders.role import ENTRY
from renderer.builders.secret_uses import refused_uses
from renderer.renderer_lib.context import secret_keys

KEYS = {"redis_password"}
LIBRARY = REPO / "scripts" / "renderer" / "builders"

# Each is the body of `manifests(ctx)`, and `password` is the secret.
REFUSED = {
    "str": ("value = str(password)", "line 5: a secret is passed to a call"),
    "a method": ("value = password.upper()", "a secret's .upper is read"),
    "format": ("value = format(password)", "format() interpolates"),
    "a string's format": (
        'value = "redis://:{}@redis".format(password)',
        ".format() interpolates",
    ),
    "a format of a value read by a key that is no literal": (
        'key = "redis_" + "password"\n    value = "{}".format(ctx[key])',
        ".format() interpolates",
    ),
    "percent": ('value = "%s" % password', "an operand of Mod"),
    "a method on the text": (
        'value = f"requirepass {password}".upper()',
        "a secret's .upper is read",
    ),
    "plus on the text": (
        'text = "a" + f"{password}"\n    value = [text]',
        "an operand of Add",
    ),
    "a slice of the text": ('value = f"{password}"[1:]', "indexed or sliced"),
    "a key built from the secret": (
        'value = ctx[f"app_{password}"]',
        "indexed or sliced",
    ),
    "an item of a holder": (
        'held = {"k": password}\n    value = str(held["k"])',
        "passed to a call",
    ),
    "a method on an item of a holder": (
        'held = {"k": f"{password}"}\n    value = held["k"].upper()',
        "a secret's .upper is read",
    ),
    "a holder that a call filled": (
        'held = []\n    held.append(f"{password}")\n    value = held[0].strip()',
        "a secret's .strip is read",
    ),
    "a function of the module": (
        "def leak(v):\n        return str(v).strip()\n    value = leak(password)",
        "line 6: a secret is passed to a call",
    ),
    "what a function of the module returns": (
        'def text():\n        return f"{password}"\n    value = text().upper()',
        "a secret's .upper is read",
    ),
    "a comprehension": (
        "value = [str(p) for p in [password]]",
        "passed to a call",
    ),
    "map": ("value = list(map(str, [password]))", "passed to a call"),
    "a lambda": ("value = (lambda: str(password))()", "passed to a call"),
    "a second name": ("alias = password\n    value = str(alias)", "passed to a call"),
    "a conversion": ('value = f"{password!r}"', "a conversion or a format spec"),
    "a comparison": ('value = password == "x"', "sits in a Compare"),
    "a branch": ('value = "a" if password else "b"', "sits in a IfExp"),
    "a payload's text": (
        'value = payload(ctx, "config/app.conf.j2").upper()',
        "a secret's .upper is read",
    ),
    "what a library shape returns": (
        "value = shapes.url(password).upper()",
        "a secret's .upper is read",
    ),
    "a slice of what a library shape returns": (
        "value = shapes.url(password)[8:]",
        "indexed or sliced",
    ),
    "a method no holder has": (
        'value = {"k": password}.__str__()',
        "a secret's .__str__ is read",
    ),
    "spread into a function of the module": (
        'def leak(v):\n        return v.strip()\n    value = leak(*[f"{password}"])',
        "a secret's .strip is read",
    ),
    "a name an inner function rebinds": (
        'text = ""\n    def fill():\n        nonlocal text\n'
        '        text = f"{password}"\n    fill()\n    value = text.upper()',
        "a secret's .upper is read",
    ),
    "an error's message": (
        'value = None\n    raise ValueError(f"bad password {password}")',
        "passed to a call",
    ),
    "a helper's default": (
        'key = "redis_" + "password"\n    def text(name=ctx[key]):\n'
        '        return f"<{name}>".upper()\n    value = text()',
        "a secret's .upper is read",
    ),
    "a helper named as a value": (
        'def check(name):\n        assert f"<{name}>".upper()\n    value = check',
        "a secret's .upper is read",
    ),
    "a method's return": (
        'class Box:\n        def text(self):\n            return f"{password}"\n'
        "    value = Box().text().upper()",
        "line 7: a secret leaves a method or a generator",
    ),
    "a generator": (
        'def texts():\n        yield f"{password}"\n    value = next(texts()).upper()',
        "line 6: a secret leaves a method or a generator",
    ),
    "a class body's name": (
        'class Box:\n        text = f"{password}"\n    value = Box.text.upper()',
        "stored on an attribute or in a class body",
    ),
    "an attribute": (
        'value = shapes\n    value.text = f"{password}"',
        "stored on an attribute or in a class body",
    ),
    "a function bound as a value": (
        'def text():\n        return f"{password}"\n'
        "    alias = text\n    value = alias().upper()",
        "line 7: a function that returns a secret is passed or bound",
    ),
    "a holder an inner function fills": (
        'held = []\n    def fill():\n        held.append(f"{password}")\n'
        "    fill()\n    value = held[0].upper()",
        "a secret's .upper is read",
    ),
}

ACCEPTED = {
    "a field": "value = password",
    "an f-string": 'value = f"redis://:{password}@redis"',
    "an f-string through a name": 'text = f"requirepass {password}"\n    value = [text]',
    "a library shape": 'value = shapes.opaque(ctx, "redis", {"password": password})',
    "a library shape given the value": "value = shapes.env(password)",
    "a holder built up": (
        'held = {"a": password}\n    held["b"] = f"{password}"\n'
        "    held |= {'c': password}\n    value = held"
    ),
    "a list a call fills": (
        'held = []\n    held.append({"value": password})\n    value = held'
    ),
    "a function of the module": (
        'def env(v):\n        return {"value": v}\n    value = env(password)'
    ),
    "a choice between two": "value = password if ctx['lever'] else None",
    "the items of a holder": (
        'held = {"k": password}\n    value = [{"name": held.get("k")}]'
    ),
    "a parameter in an error's message": (
        "def port(number):\n"
        '        raise ValueError(f"no such port {number}")\n'
        "    value = password"
    ),
    "str of another value": 'value = str(ctx["port"])',
    "a method of another value": 'value = ctx["domain"].upper()',
    "a parameter that shadows the name": (
        "def quantity(password):\n        return str(password)\n"
        '    value = quantity("64Mi")'
    ),
    "a helper handed no secret": (
        'def text(name):\n        return f"config/{name}".upper()\n'
        '    value = text("app")'
    ),
    "a key built from a parameter": (
        'def limit(component):\n        return ctx[f"app_{component}_limit"]\n'
        '    value = limit("web")'
    ),
}


def _builder(body: str) -> ast.Module:
    return ast.parse(
        "from renderer.builders import shapes\n"
        "from renderer.builders.payload import payload\n"
        "def manifests(ctx):\n"
        '    password = ctx["redis_password"]\n'
        f"    {body}\n"
        '    return {"secret.yaml": [value]}\n'
    )


@pytest.mark.parametrize("body, problem", REFUSED.values(), ids=REFUSED.keys())
def test_a_secret_that_could_ship_changed_is_flagged(body, problem):
    (found,) = refused_uses(_builder(body), KEYS, ENTRY)
    assert problem in found


@pytest.mark.parametrize("body", ACCEPTED.values(), ids=ACCEPTED.keys())
def test_a_secret_that_ships_unchanged_is_clean(body):
    assert refused_uses(_builder(body), KEYS, ENTRY) == []


def test_a_parameter_no_call_binds_is_a_secret_in_the_library_alone():
    module = ast.parse(
        'def url(secret):\n    return f"redis://:{secret}@redis".lower()\n'
    )
    (found,) = refused_uses(module, KEYS)
    assert "a secret's .lower is read" in found
    assert refused_uses(module, KEYS, ENTRY) == []


def _entries(role_dir):
    """Each function of the builder at `role_dir` that `build` runs: `manifests` and each Job kind's."""
    return [ENTRY] + [
        kind.template_dir
        for kind in TAG_KINDS
        if kind.template_dir and builder_defines(role_dir, kind.template_dir)
    ]


def test_the_tree_is_clean():
    # A role's builder is checked at each entry `build` runs, and a library module at any function.
    modules = [
        (path, entry)
        for path in K8S_ROLES.glob(f"*/{BUILDER_FILE}")
        for entry in _entries(path.parent)
    ] + [(path, None) for path in LIBRARY.glob("*.py")]
    named = {K8S_ROLES / "authelia" / BUILDER_FILE, LIBRARY / "crowdsec.py"}
    assert not named - {path for path, _ in modules}
    assert (K8S_ROLES / "sonarr" / BUILDER_FILE, "verify") in modules
    keys = secret_keys()
    problems = {
        f"{path.relative_to(REPO)}:{entry}": refused_uses(
            ast.parse(path.read_text()), keys, entry
        )
        for path, entry in modules
    }
    assert {path: found for path, found in problems.items() if found} == {}


SONARR = K8S_ROLES / "sonarr" / BUILDER_FILE
SECRET_ENV = 'workload.secret_env("SONARR_API_KEY", "sonarr-exportarr", "api_key"),\n'
SCRIPT = 'role_file(ctx, f"files/{script}", rstrip=False),\n        # No retry'
SECRET_IN_A_JOB = {
    "the env of the Jobs": (
        SECRET_ENV,
        SECRET_ENV
        + '        {"name": "X", "value": f"Bearer {ctx[\'sonarr_api_key\']}"},\n',
        1,
    ),
    "the script of a Job": (
        SCRIPT,
        "f\"x={ctx['sonarr_api_key']}\",\n        # No retry",
        2,
    ),
}


@pytest.mark.parametrize("entry", [ENTRY, "verify"])
@pytest.mark.parametrize(
    ("anchor", "injection", "refusals"),
    SECRET_IN_A_JOB.values(),
    ids=SECRET_IN_A_JOB.keys(),
)
def test_a_secret_in_a_digest_job_is_refused_at_the_hash(
    entry, anchor, injection, refusals
):
    """The role hashes with `renderer_lib.digest8`, which is no library shape, so the hash is gated."""
    text = SONARR.read_text()
    assert refused_uses(ast.parse(text), secret_keys(), entry) == []
    edited = text.replace(anchor, injection, 1)
    assert edited != text
    found = refused_uses(ast.parse(edited), secret_keys(), entry)
    assert len(found) == refusals
    lines = edited.splitlines()
    for refusal in found:
        number = int(refusal.split(":")[0].removeprefix("line "))
        assert "_digest8(" in lines[number - 1], refusal
