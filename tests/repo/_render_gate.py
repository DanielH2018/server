"""The AST detector behind the render gate: which expressions read a template's SOURCE text.

`test_guard_tests_read_renders_not_templates.py` holds the rule — the directories it scans,
the exempt modules and the tests. This module holds the pure half.

A read is spelled several ways, and all but the first hide the template path from the read
site:

* **At the read site.** `(ROLES / "x" / "templates" / "y.j2").read_text()` names the path in
  the call itself.
* **Through a binding.** A name an assignment, a `for` or a comprehension bound to a template
  path. `_bindings` resolves these to a fixed point, because one binding feeds another.
* **Through a wrapper.** `sorted(tdir.glob("*.j2"))` puts a `sorted` call where `_bindings`
  looked for a `glob`, so the loop target never bound and the read dropped out of the census.
  `_unwrap` looks through the wrapping call.
* **Through a helper's parameter.** `def f(p): return p.read_text()` called as `f(tpl)` leaves
  no template path at the read site at all. `_reading_helpers` finds the functions
  THIS module defines whose parameter is read as a file, and the call to one counts as the read.
  Only a locally defined function qualifies: `_k8s_render.render_role_template("prowlarr",
  "x.yaml.j2", {})` reads a path it builds from its `name` argument, so resolving imported
  functions would flag every sanctioned render call as a source read.
* **Through a function's return value.** `for path in _manifest_files():` where the callee
  returns `K8S_ROLES.rglob("templates/*.j2")` leaves no template path at either site.
  `_template_yielding_functions` finds the functions THIS module defines whose return is a
  template glob, and a call to one binds its loop target.
* **Through git's index.** `tracked_matching(REPO, "k8s/**/*.j2")` lists the same files a
  `rglob` would, so a call to it with a template pattern counts as a glob.
* **Through a `+` of globs.** `list(role.rglob("*.j2")) + list(role.rglob("*.yaml"))` is a
  `BinOp`, so `_unwrap` reaches no `glob` call inside it. `_enumerates_templates` recurses over
  both operands.
* **Through an import.** A template path bound in one module and read in another escaped the
  census entirely: `from _fence_probe import ORCHESTRATOR` followed by
  `ORCHESTRATOR.read_text()`. `imported_template_names` resolves a `from <module> import
  <NAME>` against the exporting module's own bindings, for a module in the same test directory
  or at the `tests` root that `pythonpath` supplies. Resolution is one hop deep: a
  path two imports away is not followed, and a module whose own bindings need a third module's
  names does not resolve.

A glob over templates is NOT itself a read. A module that enumerates `templates/*.j2` to assert
on FILENAMES reads no bytes, and a render cannot answer a filename question, so the gate's
subject — an assertion matching template text — is not what such a census does.
"""

import ast
from collections.abc import Sequence
from functools import cache
from pathlib import Path

_READ_METHODS = frozenset({"read_text", "read_bytes", "open"})
_GLOB_METHODS = frozenset({"glob", "rglob"})
# `lib.git.tracked_matching`, which takes the glob patterns after the checkout.
_INDEX_GLOB = "tracked_matching"
# A template glob inside one of these binds its loop target as the bare glob does.
_WRAPPERS = frozenset(
    {"sorted", "list", "tuple", "set", "frozenset", "reversed", "iter"}
)
# Jinja's two entry points for a template string: a read whose result goes straight into one renders
# the template, so it is not a source read.
_RENDER_CALLS = frozenset({"from_string", "Template"})


def _unwrap(node: ast.expr) -> ast.expr:
    """`node` with any wrapping `sorted`/`list`/... calls stripped off its first argument.

    A `+` of two globs is left alone here, because one node cannot stand for both operands;
    `_enumerates_templates` recurses over the `BinOp` itself instead.
    """
    while (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in _WRAPPERS
        and node.args
    ):
        node = node.args[0]
    return node


def _rendered_reads(tree: ast.Module) -> frozenset[int]:
    """The `id()` of every call nested in a Jinja render call's arguments.

    `env.from_string(path.read_text())` reads the template to RENDER it, and the assertions that
    follow are on the render. A read inside one of those arguments is therefore not a source
    read, wherever it is spelled.
    """
    found: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        called = (
            node.func.attr
            if isinstance(node.func, ast.Attribute)
            else getattr(node.func, "id", "")
        )
        if called not in _RENDER_CALLS:
            continue
        for arg in node.args:
            found.update(
                id(inner) for inner in ast.walk(arg) if isinstance(inner, ast.Call)
            )
    return frozenset(found)


def _names_a_template_path(node: ast.expr) -> bool:
    """Whether `node` builds a path that goes through a `templates/` directory or ends in `.j2`.

    A segment literal (`"templates"`), a slashed fragment (`"k8s/roles/x/templates/y.j2"`) and
    a bare `.j2` filename at the end of a path expression all count. A glob PATTERN is handled
    by `_glob_names_templates` instead: `"*.j2"` is a pattern, not a name.
    """
    for inner in ast.walk(node):
        if not (isinstance(inner, ast.Constant) and isinstance(inner.value, str)):
            continue
        value = inner.value
        if "*" in value:
            continue
        if (
            value == "templates"
            or "templates/" in value
            or value.endswith("/templates")
        ):
            return True
        if value.endswith(".j2"):
            return True
    return False


def _glob_names_templates(node: ast.Call) -> bool:
    """Whether a `glob`/`rglob`/`tracked_matching` call enumerates templates, by its pattern.

    A pattern may be an f-string: its literal parts are what name the templates.
    """
    return any(
        isinstance(part, ast.Constant)
        and isinstance(part.value, str)
        and (part.value.endswith(".j2") or "templates" in part.value)
        for arg in node.args
        for part in ast.walk(arg)
    )


def _comprehension_names(node: ast.expr) -> frozenset[str]:
    """Every bare name a comprehension's `for` clauses bind, tuple targets included."""
    return frozenset(
        target.id
        for gen in getattr(node, "generators", ())
        for target in ast.walk(gen.target)
        if isinstance(target, ast.Name)
    )


def _mentions_any(node: ast.expr, names: frozenset[str]) -> bool:
    """Whether `node` reads any of `names`."""
    return any(
        isinstance(inner, ast.Name) and inner.id in names for inner in ast.walk(node)
    )


def _enumerates_templates(
    node: ast.expr, bound: dict[str, str], yielding: frozenset[str] = frozenset()
) -> bool:
    """Whether `node` yields template paths, by its glob pattern or by the directory it globs.

    The pattern alone misses `tdir.glob("*")` over a name bound to a `templates/` directory, so
    the receiver counts too — either because it names a template path or because it is already
    bound as one.

    Two spellings put the glob somewhere a single `_unwrap` cannot reach:

    * **A `+` of globs.** `list(role.rglob("*.j2")) + list(role.rglob("*.yaml"))` is a `BinOp`,
      so BOTH operands are tried — a template glob on either side yields template paths, and
      checking only the left would miss the mirrored spelling. An operand that is a bare NAME
      resolves through `bound`, which is how `return roles + shared` reaches the globs its two
      names were assigned.
    * **A call to a function that returns the glob.** `yielding` names the functions THIS
      module defines whose `return` is a template glob, so `for path in _manifest_files():`
      binds `path` the way the bare glob does.
    * **A comprehension over a glob.** `sorted(p for p in ROLES.rglob("templates/*.j2") if ...)`
      is what three of those functions return, and the glob sits in the comprehension's own
      `for`. The element has to MENTION a name the comprehension binds, so `[(label, t) for t in
      glob]` counts — it yields the path inside a tuple — while a comprehension that throws the
      path away and yields something else does not.
    """
    call = _unwrap(node)
    if isinstance(call, ast.Name):
        return call.id in bound
    if isinstance(call, ast.BinOp) and isinstance(call.op, ast.Add):
        return any(
            _enumerates_templates(side, bound, yielding)
            for side in (call.left, call.right)
        )
    if isinstance(call, (ast.GeneratorExp, ast.ListComp, ast.SetComp)):
        return any(
            _enumerates_templates(gen.iter, bound, yielding)
            and _mentions_any(call.elt, _comprehension_names(call))
            for gen in call.generators
        )
    if (
        isinstance(call, ast.Call)
        and isinstance(call.func, ast.Name)
        and call.func.id in yielding
    ):
        return True
    if (
        isinstance(call, ast.Call)
        and isinstance(call.func, ast.Name)
        and call.func.id == _INDEX_GLOB
    ):
        return _glob_names_templates(call)
    if not (
        isinstance(call, ast.Call)
        and isinstance(call.func, ast.Attribute)
        and call.func.attr in _GLOB_METHODS
    ):
        return False
    receiver = call.func.value
    return (
        _glob_names_templates(call)
        or ast.unparse(receiver) in bound
        or _names_a_template_path(receiver)
    )


def _returned(tree: ast.Module) -> list[tuple[str, ast.expr]]:
    """Every value a function `tree` DEFINES returns, by that function's name."""
    return [
        (node.name, child.value)
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        for child in ast.walk(node)
        if isinstance(child, ast.Return) and child.value is not None
    ]


def _template_yielding_functions(
    returned: Sequence[tuple[str, ast.expr]], bound: dict[str, str]
) -> frozenset[str]:
    """The functions of `returned`, a `_returned` list, that return a template glob.

    The mirror of `_reading_helpers`, which goes the other way: there the read is in the callee
    and the path at the call site, here the glob is in the callee and the read in the caller.
    The shape is
    `def _manifest_files(): return sorted(p for p in K8S_ROLES.rglob("templates/*.j2") ...)`
    read as `for path in _manifest_files(): path.read_text()`, where neither site carries a
    template path.

    Resolved against the `bound` the caller has so far, and recomputed on every pass of
    `_bindings`' fixed point, because a return value can be a name an earlier pass bound,
    such as `roles + shared`, two locals each assigned a comprehension over a glob.
    """
    return frozenset(
        name for name, value in returned if _enumerates_templates(value, bound)
    )


def _parametrized(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> list[tuple[list[ast.expr], ast.expr]]:
    """`@pytest.mark.parametrize` on `node`, as the (targets, value) pairs `_bindings` takes.

    A parametrized test never writes the binding itself: pytest reads the argument names out of
    the decorator's first argument and passes the second argument's items in. Without this the
    path reaches the test body — and the helper that reads it — with nothing bound.
    """
    pairs: list[tuple[list[ast.expr], ast.expr]] = []
    for decorator in node.decorator_list:
        if not (
            isinstance(decorator, ast.Call)
            and isinstance(decorator.func, ast.Attribute)
            and decorator.func.attr == "parametrize"
            and len(decorator.args) >= 2
            and isinstance(names := decorator.args[0], ast.Constant)
            and isinstance(names.value, str)
        ):
            continue
        targets: list[ast.expr] = [
            ast.Name(id=name.strip(), ctx=ast.Load())
            for name in names.value.split(",")
            if name.strip()
        ]
        pairs.append((targets, decorator.args[1]))
    return pairs


def _bindings(
    tree: ast.Module, imported: frozenset[str] = frozenset()
) -> dict[str, str]:
    """The names `tree` binds to a template path, by the expression each is bound to.

    Covers the spellings a reader takes: an assignment to a path expression, a `for` over a
    template glob (wrapped in `sorted()` or not), the same `for` inside a comprehension, a
    `@pytest.mark.parametrize` whose values enumerate templates, a `for` over a TUPLE of names
    already bound this way, which is why the resolution runs to a fixed point rather than in
    one pass, and a name `imported` carries in from a sibling module.

    A path built under `tmp_path` is the module's own fixture rather than a deployed template,
    so it never binds: `test_nut_fsd_login_confined.py` lays out synthetic role trees.

    Every bare name inside a target binds, not only a target that IS one, because a census can
    yield the path inside a tuple: `for rel, template in _scanned_templates()` unpacks a
    `(label, path)` pair, and binding `rel` alongside `template` can only flag more reads than
    it should, never fewer.
    """
    pairs: list[tuple[list[ast.expr], ast.expr]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            pairs.append((node.targets, node.value))
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            pairs.append(([node.target], node.value))
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
            pairs.append(([node.target], node.iter))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            pairs.extend(_parametrized(node))

    spelled = [(targets, value, ast.unparse(value)) for targets, value in pairs]
    returned = _returned(tree)
    bound: dict[str, str] = {name: name for name in imported}
    yielding: frozenset[str] = frozenset()
    while True:
        grew = False
        if (found := _template_yielding_functions(returned, bound)) != yielding:
            yielding, grew = found, True
        for targets, value, text in spelled:
            if "tmp_path" in text:
                continue
            hit = _enumerates_templates(value, bound, yielding)
            if not hit and isinstance(
                unwrapped := _unwrap(value), (ast.Tuple, ast.List, ast.Set)
            ):
                names = [e.id for e in unwrapped.elts if isinstance(e, ast.Name)]
                hit = len(names) == len(unwrapped.elts) > 0 and all(
                    name in bound for name in names
                )
            if not hit and isinstance(value, ast.Name):
                hit = value.id in bound
            if not hit:
                hit = _names_a_template_path(value)
            if not hit:
                continue
            for target in targets:
                for name in ast.walk(target):
                    if isinstance(name, ast.Name) and name.id not in bound:
                        bound[name.id] = text
                        grew = True
        if not grew:
            return bound


def _params(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    """The positional parameter names of `node`, in call order."""
    return [a.arg for a in (*node.args.posonlyargs, *node.args.args)]


def _reading_helpers(
    tree: ast.Module, rendered: frozenset[int]
) -> dict[str, frozenset[int]]:
    """The functions `tree` DEFINES that read a positional parameter as a file.

    Keyed by function name, valued by the argument positions that get read. A call to one with
    a template path at a reading position is a template source read, whatever the call site
    spells.
    """
    helpers: dict[str, frozenset[int]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        names = _params(node)
        reads = {
            index
            for index, name in enumerate(names)
            if any(
                id(child) not in rendered and _reads_the_name(child, name)
                for child in ast.walk(node)
            )
        }
        if reads:
            helpers[node.name] = frozenset(reads)
    return helpers


def _reads_the_name(node: ast.AST, name: str) -> bool:
    """Whether `node` is a read call whose subject is exactly the bare name `name`."""
    if not isinstance(node, ast.Call):
        return False
    if isinstance(node.func, ast.Name) and node.func.id == "open" and node.args:
        subject = node.args[0]
    elif isinstance(node.func, ast.Attribute) and node.func.attr in _READ_METHODS:
        subject = node.func.value
    else:
        return False
    return isinstance(subject, ast.Name) and subject.id == name


def _imported_names(tree: ast.Module) -> list[tuple[str, str, str]]:
    """Every `from <module> import <name> [as <alias>]` in `tree`, as (module, name, alias)."""
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            for alias in node.names:
                if alias.name != "*":
                    out.append((node.module, alias.name, alias.asname or alias.name))
    return out


@cache
def _exported(source: str) -> frozenset[str]:
    """The names the module `source` binds to a template; none when it does not parse."""
    try:
        return frozenset(_bindings(ast.parse(source)))
    except SyntaxError:
        return frozenset()


def imported_template_names(source: str, siblings: dict[str, str]) -> frozenset[str]:
    """The names `source` imports from `siblings` that the exporting module binds to a template.

    `siblings` maps an importable module name to its text. A module not in it does not resolve,
    which is how a third-party or stdlib import stays out of the census.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return frozenset()
    carried = set()
    for module, name, alias in _imported_names(tree):
        text = siblings.get(module)
        if text is not None and name in _exported(text):
            carried.add(alias)
    return frozenset(carried)


def sibling_sources(directory: Path, root: Path) -> dict[str, str]:
    """Every module importable by a test in `directory`, by module name.

    `directory`'s own modules, plus the shared ones at `root` — pytest prepends a test's own
    directory, and `pythonpath` supplies `tests`.
    """
    return {
        path.stem: path.read_text()
        for place in (root, directory)
        for path in sorted(place.glob("*.py"))
        if path.name != "__init__.py"
    }


def template_source_reads(
    source: str, siblings: dict[str, str] | None = None
) -> list[str]:
    """The expressions in `source` that read a template's SOURCE text, by how they spell it."""
    tree = ast.parse(source)
    bound = _bindings(tree, imported_template_names(source, siblings or {}))
    rendered = _rendered_reads(tree)
    helpers = _reading_helpers(tree, rendered)
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or id(node) in rendered:
            continue
        if isinstance(node.func, ast.Name) and node.func.id in helpers:
            if any(
                "tmp_path" not in (text := ast.unparse(arg))
                and (text in bound or _names_a_template_path(arg))
                for index, arg in enumerate(node.args)
                if index in helpers[node.func.id]
            ):
                found.append(ast.unparse(node))
            continue
        if isinstance(node.func, ast.Name) and node.func.id == "open" and node.args:
            target = node.args[0]
        elif isinstance(node.func, ast.Attribute) and node.func.attr in _READ_METHODS:
            target = node.func.value
        else:
            continue
        text = ast.unparse(target)
        if "tmp_path" in text:
            continue
        if text in bound or _names_a_template_path(target):
            found.append(ast.unparse(node))
    return sorted(set(found))
