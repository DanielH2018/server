"""Every entry point's function-local imports execute with the module loaded from the root.

WHY `--help` IS NOT ENOUGH. `test_entry_points_answer_help.py` catches a broken top-level
import, but an import inside a subcommand never runs under `--help`. One shape:
`ha_state_model refresh` raising `ModuleNotFoundError: probe_core` while `--help` passes.
`importlib.util.find_spec` would pass it too, because the function-local
`diagnostics.probe_ha` resolved; what failed was probe_ha's own top-level `import probe_core`.
So the check imports and executes each function-local import, transitively.

Run: uv run pytest scripts/lib/tests/script_census/test_function_imports.py
"""

from pathlib import Path

from lib.function_imports import ENTRY_POINTS, check


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _keys(findings) -> set[tuple[str, str, str, str]]:
    return {(f.file, f.function, f.module, f.kind) for f in findings}


def test_a_break_two_hops_below_a_resolvable_import_is_flagged(tmp_path):
    """`find_spec("fx_tools.fx_helper")` succeeds here; only executing the chain reaches the break."""
    scripts = tmp_path / "scripts"
    _write(scripts, "fx_tools/fx_helper.py", "from fx_tools import fx_middle\n")
    _write(scripts, "fx_tools/fx_middle.py", "import fx_module_that_does_not_exist\n")
    entry = _write(
        scripts,
        "fx_tools/fx_tool.py",
        '"""Tool."""\n\n\ndef run():\n    from fx_tools import fx_helper\n\n'
        '    return fx_helper\n\n\nif __name__ == "__main__":\n    run()\n',
    )
    findings = check(entry, scripts_root=scripts)
    assert _keys(findings) == {
        ("scripts/fx_tools/fx_tool.py", "run", "fx_tools", "broken")
    }

    _write(scripts, "fx_tools/fx_middle.py", "import json\n")
    assert check(entry, scripts_root=scripts) == []


def test_a_bare_sibling_import_is_flagged_though_a_by_path_run_would_resolve_it(
    tmp_path,
):
    scripts = tmp_path / "scripts"
    _write(scripts, "fx_pkg/fx_sibling.py", "X = 1\n")
    mod = _write(
        scripts,
        "fx_pkg/fx_mod.py",
        "def run():\n    import fx_sibling\n\n    fx_sibling.X\n",
    )
    assert _keys(check(mod, scripts_root=scripts)) == {
        ("scripts/fx_pkg/fx_mod.py", "run", "fx_sibling", "broken")
    }


def test_a_module_whose_top_level_raises_is_reported_unloadable(tmp_path):
    scripts = tmp_path / "scripts"
    mod = _write(
        scripts,
        "fx_pkg/fx_mod.py",
        "raise RuntimeError('boom')\n\n\ndef run():\n    import json\n",
    )
    findings = check(mod, scripts_root=scripts)
    assert [f.kind for f in findings] == ["unloadable"]
    assert "boom" in findings[0].detail


# `ha_state_model.py` is a module other scripts also import.
MUST_COVER = frozenset(
    {"ha_state_model.py", "validate_ha_config.py", "longhorn_reap.py", "probe.py"}
)


def test_the_entry_point_set_names_the_modules_it_is_measured_against():
    names = {Path(p).name for p in ENTRY_POINTS}
    assert MUST_COVER <= names, sorted(MUST_COVER - names)
    assert len(names) >= 60, len(names)  # the --help census held 72 .py entry points


def test_every_entry_point_function_local_import_executes():
    findings = []
    for path in sorted(ENTRY_POINTS):
        findings += check(Path(path))
    assert findings == [], "\n".join(
        sorted(f"{f.kind}: {f.file} {f.function} -> {f.module}" for f in findings)
    )
