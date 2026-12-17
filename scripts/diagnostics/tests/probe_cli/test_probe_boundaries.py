"""The probe modules must reach each patched helper through its module attribute.

`monkeypatch.setattr(core, "sops_extract", ...)` rebinds the attribute on
the core module object. A module that did `from diagnostics.probe_lib.core import
sops_extract` holds its own reference in its globals, taken at import time, and
that reference never sees the patch — the test passes while patching nothing.

The failure is silent in the direction that matters: a test believing it stubbed
out SOPS would really shell out to `sops`. Splitting gen_infra_map hit exactly this,
which is why it is a check rather than a comment. A handler that takes its Prometheus and
Loki client as an argument needs no entry here: the test passes a fake instead of patching.

Run: uv run pytest scripts/diagnostics/tests/probe_cli/test_probe_boundaries.py
"""

import ast
import importlib
from pathlib import Path

import pytest

# A wrong directory (`scripts/`, one above the modules) matched only `scripts/conftest.py`, so the
# guard checked nothing.
SCRIPTS = Path(__file__).resolve().parents[3]
DIAGNOSTICS = SCRIPTS / "diagnostics"

# Naming known consumers catches a wrong directory, which an 'is non-empty' check would not.
KNOWN_CONSUMERS = frozenset(
    {
        "diagnostics/probe.py",
        "diagnostics/probe_lib/health.py",
        "diagnostics/probe_lib/monitors.py",
        "lib/observability.py",
    }
)

# Keep in step with the `monkeypatch.setattr(<module>, ...)` calls in the diagnostics tests.
PATCHED = {
    "diagnostics.probe_lib.core": frozenset({"k8s_namespace", "sops_extract"}),
    "lib.estate": frozenset({"domain", "metallb_vip"}),
}


def _probe_modules() -> list[Path]:
    """Every non-test module under `scripts/diagnostics/`, and the client the probes read through.

    Deliberately not a `probe*.py` glob: `postflight.py` reads these helpers too and
    would have slipped straight through one.

    `rglob`, not `glob`: the twelve subcommand modules moved into `probe_lib/` and a
    one-level glob saw none of them. KNOWN_CONSUMERS is what caught that, and it names a
    module in the subdirectory for exactly this reason.

    `lib/observability.py` is in the census because `k8s_endpoint` reads `estate.domain` and
    `estate.metallb_vip`, which the probe tests patch.
    """
    found = [SCRIPTS / "lib" / "observability.py"]
    for path in sorted(DIAGNOSTICS.rglob("*.py")):
        if "tests" in path.relative_to(DIAGNOSTICS).parts:
            continue
        found.append(path)
    return found


def bound_patched_names(source: str, filename: str) -> list[str]:
    """One problem line per `from <patched module> import <patched name>` in `source`."""
    problems = []
    for node in ast.walk(ast.parse(source, filename=filename)):
        if not isinstance(node, ast.ImportFrom) or node.module not in PATCHED:
            continue
        attr = node.module.rsplit(".", 1)[-1]
        for alias in node.names:
            if alias.name in PATCHED[node.module]:
                problems.append(
                    f"{filename}:{node.lineno}: `from {node.module} import {alias.name}` — "
                    f"call it as `{attr}.{alias.name}` instead, or the tests' monkeypatch "
                    "silently misses this module"
                )
    return problems


def test_the_census_reaches_the_known_consumers():
    # Without this the assertions below pass vacuously if the scan ever stops matching.
    names = {path.relative_to(SCRIPTS).as_posix() for path in _probe_modules()}
    missing = KNOWN_CONSUMERS - names
    assert not missing, (
        f"{missing} not found under {SCRIPTS}; census sees {sorted(names)}"
    )


def test_no_module_binds_a_patched_helper_by_name_is_clean():
    problems = [
        problem
        for path in _probe_modules()
        for problem in bound_patched_names(path.read_text(), path.name)
    ]
    assert not problems, "\n".join(problems)


def test_an_import_through_the_module_attribute_is_clean():
    source = (
        "from diagnostics.probe_lib import core\n"
        "from lib import estate, observability\n"
        "from lib.observability import Unreadable, prom_endpoint\n"
    )
    assert bound_patched_names(source, "ok.py") == []


@pytest.mark.parametrize(
    ("module", "name"),
    [(module, name) for module, names in PATCHED.items() for name in sorted(names)],
)
def test_binding_a_patched_name_is_flagged(module, name):
    problems = bound_patched_names(f"from {module} import {name} as alias\n", "bad.py")
    assert len(problems) == 1 and f"from {module} import {name}" in problems[0]


def test_every_patched_name_exists_on_its_module():
    # A rename that leaves PATCHED stale would quietly stop guarding that name.
    missing = sorted(
        f"{module}.{name}"
        for module, names in PATCHED.items()
        for name in names
        if not hasattr(importlib.import_module(module), name)
    )
    assert not missing, f"PATCHED names absent from their modules: {missing}"
