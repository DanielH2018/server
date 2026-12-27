"""Reconcile stays under its line ceiling (ADR-0029).

ADR-0029 makes this ceiling the trigger for reconsidering the second mechanism beside dpkg.
`_reconcile_size.py` counts reconcile and the `hosts/lib/` modules only it imports.

Run: uv run pytest hosts/lib/tests/reconcile/test_reconcile_size_census.py
"""

import math
from pathlib import Path

from _reconcile_size import census

from lib.repo_paths import REPO

LIB = REPO / "hosts" / "lib"

# The ceiling is (B + 720) * 1.3, rounded up to the next 50.
# B is the count of source lines `hosts/lib/homelab-reconcile` had when ADR-0029 set the ceiling,
# measured with `source_lines`. 720 is the growth its planned slices stated.
# The 30% is headroom for fixes inside that scope, not room for another arm.
# RULED_RAISE is two operator rulings of +50 each.
#
# DECIDED: raising CEILING is an operator ruling, never part of an ordinary change. Crossing it
# is the trigger to cut reconcile, to raise the ceiling in ADR-0029 with a reason, or
# to switch the host plan to ansible-pull.
BASE_LINES = 326
STATED_GROWTH = 720
RULED_RAISE = 100
CEILING = 1500


def derived_ceiling() -> int:
    return math.ceil((BASE_LINES + STATED_GROWTH) * 1.3 / 50) * 50 + RULED_RAISE


def over_ceiling(lib: Path, ceiling: int) -> str | None:
    """The failure message when the counted files exceed `ceiling`, else None."""
    counted = census(lib)
    total = sum(counted.values())
    if total <= ceiling:
        return None
    parts = ", ".join(f"{name}={lines}" for name, lines in counted.items())
    return (
        f"reconcile has {total} source lines, over its ceiling of {ceiling} ({parts}). "
        "Raising the ceiling is an operator ruling (ADR-0029): in this PR the operator "
        "rules whether to cut reconcile, to raise the ceiling in ADR-0029 with a reason, "
        "or to switch the host plan to ansible-pull."
    )


def test_the_ceiling_is_the_derived_number():
    assert CEILING == derived_ceiling() == 1500


def test_reconcile_is_under_its_ceiling():
    # Reconcile imports each arm with `from reconcile_lib import ufw`, half of the count.
    assert {"homelab-reconcile", "reconcile_lib/ufw.py"} <= set(census(LIB))
    assert over_ceiling(LIB, CEILING) is None


def _lib(tmp_path: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return tmp_path


def test_a_helper_only_reconcile_imports_carries_the_count_over_the_ceiling(tmp_path):
    lib = _lib(
        tmp_path,
        {
            "homelab-reconcile": "#!/usr/bin/python3\nimport helper\nx = 1\n",
            "helper.py": "y = 1\n" * 10,
        },
    )
    assert census(lib) == {"homelab-reconcile": 2, "helper.py": 10}
    assert over_ceiling(lib, 11) is not None


def test_a_module_another_program_imports_belongs_to_neither(tmp_path):
    # `shared.py` is imported by `homelab-secrets` too, so growing it is not reconcile's growth.
    lib = _lib(
        tmp_path,
        {
            "homelab-reconcile": "#!/usr/bin/python3\nimport own\nimport shared\n",
            "homelab-secrets": "#!/usr/bin/python3\nimport shared\n",
            "own.py": "a = 1\n",
            "shared.py": "import deeper\nb = 1\n",
            "deeper.py": "c = 1\n" * 50,
        },
    )
    assert census(lib) == {"homelab-reconcile": 2, "own.py": 1}
