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
from renderer.builders import source as builder_source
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
        'value = object()\n    value.text = f"{password}"',
        "stored on an attribute or in a class body",
    ),
    "a function bound as a value": (
        'def text():\n        return f"{password}"\n'
        "    alias = text\n    value = alias().upper()",
        "line 7: a function that returns a secret is passed or bound",
    ),
    "a library function bound as a value": (
        'call = payload\n    value = call(ctx, "a.j2").upper()',
        "line 5: a library function or module is passed or bound",
    ),
    "a library module bound as a value": (
        "from renderer import builders\n"
        '    module = builders.payload\n    value = module.payload(ctx, "a.j2").upper()',
        "line 6: a library function or module is passed or bound",
    ),
    "a library function a comprehension rebinds": (
        "spare = [1 for payload in [ctx]]\n"
        '    call = payload\n    value = call(ctx, "a.j2").upper()',
        "line 6: a library function or module is passed or bound",
    ),
    "a library function called through a dunder": (
        'value = payload.__call__(ctx, "a.j2").upper()',
        "line 5: a library function or module is passed or bound",
    ),
    "a holder an inner function fills": (
        'held = []\n    def fill():\n        held.append(f"{password}")\n'
        "    fill()\n    value = held[0].upper()",
        "a secret's .upper is read",
    ),
    "a match pattern that compares": (
        'match ctx:\n        case {"redis_password": "x"}:\n            pass\n'
        "    value = None",
        "line 6: a match pattern tests a secret",
    ),
    "a frame's locals": (
        "value = f\"{sys._getframe().f_locals['password']}\".upper()",
        "f_locals reads a variable by its name",
    ),
    "what plain returns of a copy of ctx": (
        "from renderer.builders.secret import plain\n"
        "    value = plain(dict(ctx))[ctx['key']].upper()",
        "a secret's .upper is read",
    ),
    "what unwrap returns of ctx": (
        "from renderer.builders.secret import unwrap as text\n"
        "    value = text(ctx)[ctx['key']].upper()",
        "a secret's .upper is read",
    ),
    "a payload imported under another name": (
        "from renderer.builders.payload import payload as text\n"
        '    value = text(ctx, "config/app.conf.j2").upper()',
        "a secret's .upper is read",
    ),
    "a payload called by its module's dotted path": (
        "import renderer.builders.payload\n"
        '    value = renderer.builders.payload.payload(ctx, "app.conf.j2").upper()',
        "a secret's .upper is read",
    ),
    "a formatter read from __builtins__": (
        'value = __builtins__["format"](ctx[ctx["key"]])',
        "__builtins__ reads a variable by its name",
    ),
    "a payload reached from the library's parent package": (
        "from renderer import builders\n"
        '    value = builders.payload.payload(ctx, "app.conf.j2").upper()',
        "a secret's .upper is read",
    ),
    "a payload reached from the top package": (
        "import renderer.renderer_lib\n"
        '    value = renderer.builders.payload.payload(ctx, "app.conf.j2").upper()',
        "a secret's .upper is read",
    ),
    "a module whose name only starts as the library's": (
        "from renderer.builders_extra import url\n    value = url(password)",
        "passed to a call",
    ),
    "a formatter imported under another name": (
        "from builtins import format as fmt\n    value = fmt(ctx[ctx['key']])",
        "format is imported as fmt",
    ),
    "logging's formatMessage": (
        'value = logging.Formatter("{redis_password}", style="{")'
        ".formatMessage(logging.makeLogRecord(dict(ctx)))",
        "formatMessage() interpolates",
    ),
    "a formatter's _vformat": (
        'value = string.Formatter()._vformat("{redis_password}", (), dict(ctx), set(), 2)',
        "_vformat() interpolates",
    ),
    "getattr by a computed name": (
        'value = getattr("{redis_password}", "_".join(["format", "map"]))(dict(ctx))',
        "getattr reads an attribute by a name the check cannot read",
    ),
    "getattr bound as a value": (
        'read = getattr\n    value = read("{redis_password}", "for" + "mat_map")(dict(ctx))',
        "getattr is passed or bound as a value",
    ),
    "__getattribute__ by a computed name": (
        'value = "{redis_password}".__getattribute__("for" + "mat_map")(dict(ctx))',
        "__getattribute__ reads an attribute by a name the check cannot read",
    ),
    "locals": (
        "value = f\"{locals()['password']}\".upper()",
        "locals reads a variable by its name",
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
    "a holder a match takes apart": (
        "match [password]:\n        case [captured]:\n            value = captured"
    ),
    "a format of literals alone": 'value = ["{}-{}".format("a", "b"), password]',
    "a context key named format": 'value = [ctx["loki_config"]["format"], password]',
}

# Each passes the check, and the module docstring of `secret_uses` names it as a bound.
# One checked with no entry is a library module, and one checked at ENTRY a role's builder.
BOUNDS = {
    "text a library function is handed with a secret written into it": (
        None,
        "def shout(text):\n    return text.upper()\n",
    ),
    "a literal key a library reads from a dict a role built": (
        None,
        'def opaque(data):\n    return {"password": f"{data[\'password\']}".upper()}\n',
    ),
    "a literal key a library reads from a dict it built around a parameter": (
        None,
        "def text(ctx, key):\n    return f\"{ {'all': ctx}['all'][key]}\".upper()\n",
    ),
    "a library parameter handed to plain": (
        None,
        "from renderer.builders.secret import plain\n"
        "def digest(value):\n    return json.dumps(plain(value)).upper()\n",
    ),
    "text that sits as an item of a holder and a tuple target unpacks": (
        ENTRY,
        "def manifests(ctx):\n"
        "    text = f\"<{ctx['redis_password']}>\"\n"
        "    for first, second in [text]:\n        pass\n"
        '    return {"secret.yaml": [first]}\n',
    ),
    "a library class bound as a value": (
        ENTRY,
        "from renderer.builders.secret import SecretRef\n"
        "def manifests(ctx):\n"
        "    ref = SecretRef\n"
        '    return {"secret.yaml": [ref]}\n',
    ),
    "a callee outside the module and the library that formats": (
        ENTRY,
        "def manifests(ctx):\n"
        "    value = jinja2.Template('{{ \"{}\".format(redis_password) | upper }}')"
        ".render(ctx)\n"
        '    return {"secret.yaml": [value]}\n',
    ),
}

# Each binds a name to the secret, and `bound` reads the secret back through it.
BINDINGS = {
    "a starred name": ("first, *rest = [1, password]", "rest[0]"),
    "a name paired against a starred value": (
        "first, second = *[1, password], *[]",
        "second",
    ),
    "a helper's *args": (
        "def text(*parts):\n        return parts[0]",
        "text(password)",
    ),
    "a helper's **kwargs": (
        'def text(**named):\n        return named["k"]',
        "text(k=password)",
    ),
    "a value after a spread": (
        "def text(first, second):\n        return second",
        "text(*[1], password)",
    ),
    "a match capture": (
        'match ctx:\n        case {"redis_password": captured}:\n            pass',
        "captured",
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


@pytest.mark.parametrize("binding, bound", BINDINGS.values(), ids=BINDINGS.keys())
def test_a_bound_secret_ships_in_a_field_and_is_refused_a_transform(binding, bound):
    # Both halves, because an untracked name is clean anywhere.
    shipped = _builder(f'{binding}\n    value = f"<{{{bound}}}>"')
    changed = _builder(f'{binding}\n    value = f"<{{{bound}}}>".upper()')
    assert refused_uses(shipped, KEYS, ENTRY) == []
    (found,) = refused_uses(changed, KEYS, ENTRY)
    assert "a secret's .upper is read" in found


@pytest.mark.parametrize("body, problem", REFUSED.values(), ids=REFUSED.keys())
def test_a_secret_that_could_ship_changed_is_flagged(body, problem):
    found = refused_uses(_builder(body), KEYS, ENTRY)
    assert sum(problem in line for line in found) == 1, found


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


@pytest.mark.parametrize("entry, source", BOUNDS.values(), ids=BOUNDS.keys())
def test_a_route_past_a_documented_bound_is_clean(entry, source):
    assert refused_uses(ast.parse(source), KEYS, entry) == []


def test_the_tree_is_clean():
    # A role's builder, parts and all, is entered at `manifests` and at each Job kind's
    # function it defines, and a library module at any function.
    entries = [ENTRY, *(kind.builder_entry for kind in TAG_KINDS if kind.builder_entry)]
    roles = [
        (builder.parent, entry)
        for builder in K8S_ROLES.glob(f"*/{BUILDER_FILE}")
        for entry in entries
        if builder_defines(builder.parent, entry)
    ]
    # The module that forks a builder writes its secrets as JSON, and the one that makes the
    # tokens swaps them for values. Both run in the parent, so neither is builder library.
    parent_only = {LIBRARY / "isolation.py", LIBRARY / "secret_tokens.py"}
    libraries = sorted(set(LIBRARY.glob("*.py")) - parent_only)
    named = {
        (K8S_ROLES / "authelia", ENTRY),
        (K8S_ROLES / "observability", ENTRY),
        (K8S_ROLES / "sonarr", "verify"),
    }
    assert not named - set(roles)
    assert LIBRARY / "crowdsec.py" in libraries
    keys = secret_keys()
    problems = {
        **{
            f"{role.relative_to(REPO)} {entry}": builder_source.refusals(
                builder_source.parse(role), keys, entry
            )
            for role, entry in roles
        },
        **{
            f"{path.relative_to(REPO)} None": refused_uses(
                ast.parse(path.read_text()), keys
            )
            for path in libraries
        },
    }
    assert {where: found for where, found in problems.items() if found} == {}
