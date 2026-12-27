"""A runtime module must not from-import a name its test suite patches on the source module.

`monkeypatch.setattr(bridge.common, "log", ...)` rebinds the attribute on the module object.
A module that did `from bridge.common import log` holds its own reference in its globals,
taken at import time, and that reference never sees the patch — the test passes while
patching nothing. The failure is silent in the direction that matters: a test believing it
stubbed a network call would really make it.

The consumers are derived, not listed: every k8s role whose `files/` imports a runtime module
defined under ANOTHER role's `files/`, plus that other role. That pair is monitor-bridge and
autofix-bridge; a hardcoded pair would let a third role join the rule silently unchecked.

A module is identified by its dotted path under `files/`, so the census sees a module at any
depth and a test's own alias for it (`from bridge import config as cfg`) resolves to the
module it names. A one-level `glob("*.py")` or a `"bridge.common" in text` substring would
both go quiet the moment the shared module moved into a package.

Run: uv run pytest tests/services/monitor_bridge/test_bridge_patch_boundary.py
"""

from functools import cache
import ast

from _helpers import (
    K8S_ROLES,
    REPO,
    import_bindings,
    imported_module_ids,
    module_of,
    python_modules,
)
from _role_census import role_dirs
from lib.git import tracked_matching


@cache
def _roles_with_files():
    """Role name -> {module id: path} for every k8s role that ships Python under files/."""
    return {
        role.name: python_modules(role / "files")
        for role in role_dirs(K8S_ROLES)
        if (role / "files").is_dir()
    }


@cache
def _consumer_roots():
    """Every k8s role's files/ that shares a runtime module with another role, either way."""
    per_role = _roles_with_files()
    every_id = {i for modules in per_role.values() for i in modules}
    imported = {
        name: set().union(
            *(
                imported_module_ids(
                    ast.parse(path.read_text(errors="ignore"), filename=str(path)),
                    every_id,
                )
                for path in modules.values()
            )
        )
        for name, modules in per_role.items()
    }
    roots = set()
    for name, modules in per_role.items():
        for other, other_modules in per_role.items():
            if other == name:
                continue
            if imported[name] & (set(other_modules) - set(modules)):
                roots |= {name, other}
    return [K8S_ROLES / name / "files" for name in sorted(roots)]


def _suite_files():
    """Every Python module under a consumer role's tests/ — the suites this rule binds.

    Every consumer's non-test modules are checked against the union of what any of those
    suites patches, since the shared module is shared between them. Tests live in `tests/`,
    a sibling of the `files/` roots `_consumer_roots()` returns, not inside `files/` itself.

    The glob is every `*.py`, not `test_*.py` + `conftest.py`. A shared helper module —
    monitor-bridge's `_fake_sources.py`, which every `run_once` suite shares — can
    patch a runtime module exactly as a test does,
    and under the narrower glob those patches would be invisible to this rule, so a from-import
    of one of those names would pass.
    """
    return tracked_matching(
        REPO,
        *(f"k8s/roles/{root.parent.name}/tests/*.py" for root in _consumer_roots()),
    )


def _runtime_modules():
    """Id -> path for every non-test module under a consumer role's files/, at any depth."""
    found = {}
    for base in _consumer_roots():
        found.update(python_modules(base))
    return found


def _loaded_by_path(tree, module_names):
    """Local name -> module id for every `m = importlib.util.module_from_spec(...)` naming one.

    autofix-bridge's test loads its bind-mounted script by path, so no import statement binds
    `autofix` and `import_bindings` alone would leave every patch on it out of the census.
    """
    bound = {}
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Call)
            and getattr(node.value.func, "attr", None) == "module_from_spec"
        ):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id in module_names:
                    bound[t.id] = t.id
    return bound


def _patched_names_by_module(test_files=None, module_names=None):
    """Map each runtime module to the attributes any suite assigns or patches.

    Returns `{module: {name}}`.

    AST walk, not a regex — a line-oriented regex over `monkeypatch.setattr(bridge.common, "X"`
    misses the wrapped form ruff format produces and misses plain `bridge.common.X = ...`
    assignment entirely. The test's local name for a module is resolved through its own imports.
    """
    test_files = _suite_files() if test_files is None else test_files
    if module_names is None:
        module_names = set(_runtime_modules())
    names = {}

    for path in test_files:
        tree = ast.parse(path.read_text(errors="ignore"), filename=str(path))
        bound = import_bindings(tree, module_names) | _loaded_by_path(
            tree, module_names
        )

        def _add(target, name, bound=bound):
            module = module_of(target, bound, module_names)
            if module:
                names.setdefault(module, set()).add(name)

        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                fn = node.func
                is_setattr = (
                    isinstance(fn, ast.Attribute) and fn.attr in ("setattr", "delattr")
                ) or (isinstance(fn, ast.Name) and fn.id in ("setattr", "delattr"))
                if is_setattr and len(node.args) >= 2:
                    target, attr = node.args[0], node.args[1]
                    if isinstance(attr, ast.Constant) and isinstance(attr.value, str):
                        _add(target, attr.value)
            targets = []
            if isinstance(node, ast.Assign):
                targets = node.targets
            elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
                targets = [node.target]
            for t in targets:
                if isinstance(t, ast.Attribute):
                    _add(t.value, t.attr)
    return names


def _unqualified_binds(patched, modules):
    """Every `from <M> import <name>` in `modules` where `<name>` is patched on `<M>`.

    `<M>` is a module id, so `from bridge.config import PROM_URL` is checked against
    `patched["bridge.config"]`. A `from bridge import config` names a module, not a patched
    name, and `bridge` is never a patched module, so it passes — as it should.
    """
    problems = []
    for path in modules:
        tree = ast.parse(path.read_text(errors="ignore"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom) or node.module not in patched:
                continue
            for alias in node.names:
                if alias.name in patched[node.module]:
                    problems.append(
                        f"{path.name}:{node.lineno}: `from {node.module} import "
                        f"{alias.name}` — call it as `{node.module}.{alias.name}` "
                        "instead, or the tests' monkeypatch silently misses this module"
                    )
    return problems


def test_the_census_reads_the_real_suites():
    # monitor-bridge's tests patch no runtime module, so the member is autofix-bridge's `autofix`,
    # which its test loads by path and patches through that binding.
    patched = _patched_names_by_module()
    assert {"autofix"} <= patched.keys(), sorted(patched)
    assert {"_request", "DRY_RUN"} <= patched["autofix"], sorted(patched["autofix"])


def test_no_module_binds_a_patched_name_by_name():
    patched = _patched_names_by_module()
    problems = _unqualified_binds(patched, sorted(_runtime_modules().values()))
    assert not problems, "\n".join(problems)


def _top_level_bindings(path):
    """Every name a module binds at its top level: def, class, assignment, import."""
    bound = set()
    for node in ast.parse(path.read_text(errors="ignore"), filename=str(path)).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            bound |= {t.id for t in targets if isinstance(t, ast.Name)}
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            bound |= {(a.asname or a.name).split(".")[0] for a in node.names}
    return bound


def test_every_patched_name_exists_on_its_module():
    # Checked by AST: autofix-bridge's files/ is not on pytest's pythonpath.
    by_id = _runtime_modules()
    missing = []
    for module, names in sorted(_patched_names_by_module().items()):
        bound = _top_level_bindings(by_id[module])
        missing += [f"{module}.{n}" for n in sorted(names) if n not in bound]
    assert not missing, f"patched names absent from their module: {missing}"


def test_checker_fires_on_a_synthesized_bad_sample(tmp_path):
    """Prove the checker can actually fail, not just pass vacuously.

    A guard is structurally unable to fail when no input can make its check report a problem.
    Synthesize the exact shape the
    rule forbids (a from-import of a patched name) and confirm `_unqualified_binds` catches it.
    """
    bad = tmp_path / "bad_consumer.py"
    bad.write_text(
        "from bridge.common import log\nfrom bridge.config import PROM_URL\n\nlog(PROM_URL)\n"
    )
    patched = {"bridge.common": {"log"}, "bridge.config": {"PROM_URL"}}
    problems = _unqualified_binds(patched, [bad])
    assert len(problems) == 2, problems
    assert "bad_consumer.py" in problems[0] and "log" in problems[0]
    assert "PROM_URL" in problems[1]

    # A qualified import of the same name must not be flagged.
    good = tmp_path / "good_consumer.py"
    good.write_text(
        "import bridge.common\nimport bridge.config as cfg\n\n"
        "bridge.common.log(cfg.PROM_URL)\n"
    )
    assert not _unqualified_binds(patched, [good])

    # And the census itself: a wrapped setattr and a bare assignment both count.
    bad_test = tmp_path / "test_bad.py"
    bad_test.write_text(
        "import bridge.config\n\n"
        "def test_x(monkeypatch):\n"
        "    monkeypatch.setattr(\n"
        '        bridge.config, "PROM_URL", "x"\n'
        "    )\n"
        "    bridge.config.LOKI_URL = 'y'\n"
    )
    assert _patched_names_by_module([bad_test], {"bridge.config"}) == {
        "bridge.config": {"PROM_URL", "LOKI_URL"}
    }
