"""land_lib's import rules: the ones that a program would break on.

No module imports the pipeline, and a module in `LIMITS` imports only what its entry lists.
Modules under `core/` import only each other and the stdlib modules in `PURE_STDLIB`.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_imports.py
"""

import ast
from pathlib import Path

LIB = Path(__file__).resolve().parents[2] / "land_lib"
# The pure decisions under `core/`, named as paths from `land_lib/`.
CORE = frozenset(
    {
        "core/queue_state",
        "core/queue_machine",
        "core/invariants",
        "core/landing_state",
        "core/landing_actions",
        "core/landing_machine",
    }
)
# What a module under `core/` may import beside its siblings: none of these does I/O.
PURE_STDLIB = frozenset(
    {"collections.abc", "dataclasses", "enum", "functools", "itertools", "typing"}
)
# The land_lib modules a program outside a landing loads, each with all it may import.
LIMITS = {
    # The fan-out review unit imports it outside the venv.
    "closing_keywords": set(),
    # cc-wait's `land` source runs under `uv run --no-project`.
    "land_probe": {"detach", "outcome"},
}


def _land_lib_imports(path: Path) -> set[str]:
    """The land_lib modules `path` imports, each as a path from `land_lib/` with no suffix."""
    found = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if not isinstance(node, ast.ImportFrom) or not node.module:
            continue
        if node.module != "deploy_tools.land_lib" and not node.module.startswith(
            "deploy_tools.land_lib."
        ):
            continue
        within = node.module.removeprefix("deploy_tools.land_lib").lstrip(".")
        package = within.replace(".", "/")
        if (LIB / package).is_dir():
            found.update(f"{package}/{a.name}".lstrip("/") for a in node.names)
        else:
            found.add(package)
    return found


def _present() -> set[str]:
    return {p.relative_to(LIB).with_suffix("").as_posix() for p in LIB.rglob("*.py")}


def _impure_imports(path: Path) -> set[str]:
    """What `path` imports that is neither a module under `core/` nor in `PURE_STDLIB`."""
    found = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
    return {
        name
        for name in found
        if name not in PURE_STDLIB
        and name != "deploy_tools.land_lib.core"
        and not name.startswith("deploy_tools.land_lib.core.")
    }


def _refused(name: str, imports: set[str]) -> set[str]:
    """Which of module `name`'s `imports` a rule refuses; none may import the pipeline."""
    return imports - LIMITS[name] if name in LIMITS else imports & {"pipeline"}


def test_no_module_imports_what_its_rule_refuses():
    present = _present()
    assert {*LIMITS, "pipeline"} <= present
    for name in sorted(present):
        refused = _refused(name, _land_lib_imports(LIB / f"{name}.py"))
        assert not refused, f"{name} imports {sorted(refused)}"


def test_the_guard_would_catch_a_phase_importing_the_pipeline(tmp_path):
    """The reject half: the reader must see both import forms."""
    p = tmp_path / "x.py"
    p.write_text(
        "from deploy_tools.land_lib import pipeline\nfrom deploy_tools.land_lib.deploy import deploy_phase\n"
    )
    got = _land_lib_imports(p)
    assert got == {"pipeline", "deploy"}
    assert _refused("merge", got) == {"pipeline"}
    assert _refused("land_probe", got) == _refused("closing_keywords", got) == got


def test_core_imports_nothing_that_does_io():
    present = _present()
    assert CORE <= present, f"missing under core/: {sorted(CORE - present)}"
    for name in sorted(n for n in present if n.startswith("core/")):
        assert not _impure_imports(LIB / f"{name}.py"), name


def test_the_guards_would_catch_a_core_module_importing_turn_or_os(tmp_path):
    p = tmp_path / "x.py"
    p.write_text(
        "import os\n"
        "from dataclasses import dataclass\n"
        "from deploy_tools.land_lib import turn\n"
        "from deploy_tools.land_lib.core.queue_state import Place\n"
        "from deploy_tools.land_lib.core import invariants\n"
    )
    assert _impure_imports(p) == {"os", "deploy_tools.land_lib"}
    assert _land_lib_imports(p) == {"turn", "core/queue_state", "core/invariants"}
