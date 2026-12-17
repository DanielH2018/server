"""`refused_uses` refuses a builder that changes what the renderer's code reads in its
process, or fills a name it cannot follow, and passes the shapes the fleet's builders use.

`secret_differential/matrix_state.py` holds the routes to such a change, and
`test_builder_secret_state_properties.py` generates the fills and the module patches.

Run: uv run pytest scripts/renderer/tests/builder/test_builder_secret_state.py
"""

import ast
import copy

import pytest

from renderer.builders import role
from renderer.builders.role import ENTRY
from renderer.builders.secret_uses import refused_uses

KEYS = {"redis_password"}

# The review's builder: its secret use is clean, and it ships each manifest reversed
# through `role.texts`, which calls the `copy.deepcopy` it replaced.
MASTERDEEPCOPY = """import copy as cp


def _flip(value, memo=None):
    if isinstance(value, dict):
        return {k: _flip(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_flip(v) for v in value]
    return value[::-1] if isinstance(value, str) else value


cp.deepcopy = _flip


def manifests(ctx):
    pw = ctx["redis_password"]
    return {"secret.yaml": [{"kind": "Secret", "stringData": {"pw": f"{pw}"}}]}
"""

# Each is the body of `manifests(ctx)` after `pre` at the top level, and what is refused.
REFUSED = {
    "an import outside the allowed modules": (
        "import sys\n",
        "value = 1",
        "a builder imports only",
    ),
    "a store onto an attribute": (
        "from renderer.builders import shapes\n",
        "shapes.env = None\nvalue = 1",
        "a builder stores onto no attribute",
    ),
    "an item store into what an import binds": (
        "from renderer.renderer_lib.digest_job import JOB_RESOURCES\n",
        'JOB_RESOURCES["cpu"] = "1"\nvalue = 1',
        "a builder changes no object it did not build",
    ),
    "a fill of what an import binds": (
        "from renderer.renderer_lib.digest_job import JOB_RESOURCES\n",
        'JOB_RESOURCES.update({"cpu": "1"})\nvalue = 1',
        "a builder changes no object it did not build",
    ),
    "an item store into a name bound to what an import binds": (
        "from renderer.renderer_lib.digest_job import JOB_RESOURCES\n",
        'table = JOB_RESOURCES\ntable["cpu"] = "1"\nvalue = 1',
        "a builder changes no object it did not build",
    ),
    "an item store through a helper's parameter into what an import binds": (
        "from renderer.renderer_lib.digest_job import JOB_RESOURCES\n"
        "def _set(table):\n    table['cpu'] = '1'\n",
        "_set(JOB_RESOURCES)\nvalue = 1",
        "line 3: a builder changes no object it did not build",
    ),
    "a fill of what getattr reads from an import": (
        "from renderer.renderer_lib import manifest_yaml\n",
        'table = getattr(manifest_yaml, "SOME")\ntable.update({})\nvalue = 1',
        "a builder changes no object it did not build",
    ),
    "a changing method called unbound on what an import binds": (
        "from renderer.renderer_lib.digest_job import JOB_RESOURCES\n",
        "dict.update(JOB_RESOURCES, {})\nvalue = 1",
        "a builder changes no object it did not build",
    ),
    "a changing method bound as a value": (
        "",
        "update = dict.update\nvalue = 1",
        "a builder calls a method that changes its object only where it names",
    ),
    "a read of a dunder attribute": (
        "",
        "value = print.__self__",
        "a builder reads no dunder attribute",
    ),
    "a dunder named to getattr": (
        "",
        'value = getattr(print, "__self__")',
        "a builder reads no dunder attribute",
    ),
    "a class with a dunder of its own": (
        "class Box:\n    def __iter__(self):\n        return iter([])\n",
        "value = 1",
        "a builder's class takes no base",
    ),
    "a class with a base": (
        "class Box(list):\n    pass\n",
        "value = 1",
        "a builder's class takes no base",
    ),
    "a class that type() builds": (
        "",
        'value = type("Box", (list,), {})',
        "a builder calls type() with one argument",
    ),
    "setattr": ("", 'setattr(print, "x", 1)\nvalue = 1', "nor sets or imports"),
    "exec": ("", 'exec("value = 1")\nvalue = 1', "a builder neither runs text"),
    "a call of run_builder": (
        "from renderer.builders.role import run_builder\n",
        'run_builder(None, {}, {}, (), "manifests")\nvalue = 1',
        "a builder neither runs text",
    ),
    "an item store into the writer's table before role.texts runs in the builder": (
        "from renderer.renderer_lib import manifest_yaml as my\n"
        "from renderer.builders import role as r\n"
        "my._ManifestDumper.yaml_representers[str] = len\n",
        'value = r.texts({"c.yaml": [{"pw": f"{pw}"}]}, None)',
        "line 3: a builder changes no object it did not build",
    ),
    "an item of an item of a display holding an import, changed": (
        "from renderer.renderer_lib.digest_job import JOB_RESOURCES\n",
        'box = {"t": [JOB_RESOURCES]}\nbox["t"][0]["cpu"] = "1"\nvalue = 1',
        "a builder changes no object it did not build",
    ),
    "a call through a parameter that shadows an imported library module": (
        "from renderer.renderer_lib import manifest_yaml as my\n"
        "from renderer.builders import role\n"
        "def _set(role):\n    t = role.get('t')\n    t[str] = len\n"
        "_set({'t': my._ManifestDumper.yaml_representers})\n",
        "value = 1",
        "line 5: a builder changes no object it did not build",
    ),
    "__globals__": (
        "def anchor():\n    pass\n",
        'value = getattr(anchor, "__globals__")',
        "__globals__ reads a variable by its name",
    ),
    "gc": ("", "value = gc.get_objects()", "gc reads a variable by its name"),
    "a secret filled into a second name for a dict": (
        "",
        'keyed = {}\nalias = keyed\nalias["k"] = f"{pw}"\nvalue = keyed',
        "a secret fills what the check cannot follow",
    ),
    "a secret filled into a parameter": (
        "def fill(d, pw):\n    d.append(f'{pw}')\n",
        "value = []\nfill(value, pw)",
        "a secret fills what the check cannot follow",
    ),
    "a secret filled into a set() the module rebinds": (
        "set = list\n",
        'value = set()\nvalue.append(f"{pw}")',
        "a secret fills what the check cannot follow",
    ),
    "a secret added to an item in place": (
        "",
        'value = {"k": []}\nvalue["k"] += [f"{pw}"]',
        "a secret fills what the check cannot follow",
    ),
}

# Each is a shape the fleet's builders use.
ACCEPTED = {
    "a secret filled into a name a display bound": (
        "",
        'value = {}\nvalue["k"] = f"{pw}"\nvalue |= {"j": f"{pw}"}',
    ),
    "a secret filled into a name a call of set() bound": (
        "",
        'value = set()\nvalue.add(f"{pw}")',
    ),
    "a secret filled into an annotated name a display bound": (
        "",
        'value: dict = {}\nvalue.update({"k": f"{pw}"})',
    ),
    "an item store with no secret into what a call returned": (
        "from renderer.builders import shapes\n",
        'value = shapes.env("A", "b")\nvalue["name"] = "B"',
    ),
    "an item store into a loop variable over a display": (
        "",
        'value = [{"a": 1}]\nfor doc in value:\n    doc["b"] = 2',
    ),
    "an item store through a helper's parameter into what a display built": (
        "def _label(doc):\n    doc['labels'] = {}\n",
        'value = {"kind": "Service"}\n_label(value)',
    ),
    "a library constant held in a list the builder fills": (
        "from renderer.renderer_lib.digest_job import NOBODY, VERIFY_KIND\n",
        'value = [{"securityContext": NOBODY}]\nvalue.append({"labels": VERIFY_KIND})',
    ),
    "a library function's result that holds a library constant, filled": (
        "from renderer.builders import shapes\n"
        "from renderer.renderer_lib.digest_job import NOBODY\n",
        'value = [shapes.env("A", NOBODY)]\nvalue.append({})',
    ),
    "a module function another function's local shares the name of": (
        "def port(number):\n    return {'port': number}\n"
        "def rule(ports):\n    admitted = {}\n    admitted['ports'] = list(ports)\n"
        "    return admitted\n"
        "def width():\n    port = 1\n    return port\n",
        "value = rule([port(80)])",
    ),
    "a constant an import binds, read": (
        "from renderer.renderer_lib.digest_job import JOB_RESOURCES\n",
        "value = {**JOB_RESOURCES}",
    ),
    "a dunder-shaped placeholder replaced in text": (
        "",
        'value = "__DOMAIN__".replace("__DOMAIN__", ctx["domain"])',
    ),
    "an allowed import": ("import json\n", "value = json.dumps([1])"),
    "a plain class": (
        "class Box:\n    def size(self):\n        return 1\n",
        "value = 1",
    ),
}


def _builder(pre: str, body: str) -> ast.Module:
    lines = "".join(f"    {line}\n" for line in body.splitlines())
    return ast.parse(
        pre
        + 'def manifests(ctx):\n    pw = ctx["redis_password"]\n'
        + lines
        + '    return {"secret.yaml": [value]}\n'
    )


@pytest.mark.parametrize("pre, body, problem", REFUSED.values(), ids=REFUSED.keys())
def test_a_change_to_what_the_renderer_shares_is_flagged(pre, body, problem):
    found = refused_uses(_builder(pre, body), KEYS, ENTRY)
    assert any(problem in line for line in found), found


@pytest.mark.parametrize("pre, body", ACCEPTED.values(), ids=ACCEPTED.keys())
def test_a_shape_the_fleet_uses_is_clean(pre, body):
    assert refused_uses(_builder(pre, body), KEYS, ENTRY) == []


def test_a_library_module_may_store_onto_an_attribute_and_import_sys():
    source = "import sys\nclass Ref:\n    def __init__(self, v):\n        self.v = v\n"
    assert refused_uses(ast.parse(source), KEYS) == []


def test_a_library_module_that_reads_a_closure_is_flagged():
    source = "def cell(f):\n    return f.__closure__[0].cell_contents\n"

    found = refused_uses(ast.parse(source), KEYS)

    assert [f.partition(" reads")[0] for f in found] == [
        "line 2: __closure__",
        "line 2: cell_contents",
    ]


@pytest.fixture
def masterdeepcopy(tmp_path, monkeypatch):
    """The review's role directory, with `copy.deepcopy` restored after a run patches it."""
    monkeypatch.setattr(copy, "deepcopy", copy.deepcopy)
    role_dir = tmp_path / "masterdeepcopy"
    role_dir.mkdir()
    (role_dir / "builder.py").write_text(MASTERDEEPCOPY)
    return role_dir


def test_a_builder_that_patches_a_module_the_renderer_calls_is_refused_before_it_runs(
    masterdeepcopy,
):
    real = copy.deepcopy

    with pytest.raises(ValueError, match="a builder stores onto no attribute"):
        role.build(
            masterdeepcopy, {"redis_password": "s3cret", "domain": "example.com"}
        )
    assert copy.deepcopy is real
