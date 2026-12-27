"""land.sh is an exec shim over land.py, and stays the name everything invokes.

These run the shim as a process: pytest's `pythonpath` would hide an import the installed
`scripts/` root cannot resolve, and a directly-invoked script gets only that root and its own
directory on sys.path.

Run: uv run pytest scripts/deploy_tools/tests/land_merge/test_land_shim.py
"""

import os
import subprocess
from pathlib import Path

_SH = Path(__file__).resolve().parents[2] / "land.sh"
_KEPT_UV_VARS = frozenset({"UV_NO_GROUP", "UV_NO_DEV", "UV_CACHE_DIR"})


def _env_without_the_active_venv() -> dict[str, str]:
    """`os.environ` with the markers that would let a nested `uv run` skip project resolution.

    The suite itself runs under `uv run`, which exports `VIRTUAL_ENV`; a nested `uv run`
    then reuses that environment instead of resolving a project from its working directory.
    A session invoking land.sh from a scratch directory has no such variable, so a test that
    inherits one cannot see the failure this file exists to catch.

    The group selection and the cache survive: under CI's `UV_NO_GROUP=lint` the nested sync would
    otherwise build `actionlint-py`, whose sdist fetches a GitHub release (#7788), and
    without `UV_CACHE_DIR` it would fetch every package into an empty cache.
    """
    return {
        k: v
        for k, v in os.environ.items()
        if k != "VIRTUAL_ENV" and (not k.startswith("UV_") or k in _KEPT_UV_VARS)
    }


def test_the_nested_run_keeps_the_group_selection_and_drops_the_venv(monkeypatch):
    monkeypatch.setenv("UV_NO_GROUP", "lint")
    monkeypatch.setenv("VIRTUAL_ENV", "/somewhere/.venv")
    env = _env_without_the_active_venv()
    assert env["UV_NO_GROUP"] == "lint"
    assert "VIRTUAL_ENV" not in env


def test_the_shim_runs_from_any_cwd(tmp_path):
    """`uv run` resolves the project from its caller's working directory.

    Without the shim's own cd, a landing started from anywhere outside a checkout dies at
    import with `ModuleNotFoundError: yaml` -- before land.py can print a verdict or
    annotate anything.
    """
    r = subprocess.run(
        ["bash", str(_SH), "--help"],
        cwd=tmp_path,
        env=_env_without_the_active_venv(),
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert r.returncode == 0, r.stderr
    assert "Verdicts printed on stdout" in r.stdout
