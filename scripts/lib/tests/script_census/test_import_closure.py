"""`closure` names every file a shipped script imports, and refuses an import that would not ship."""

import pytest

from lib.import_closure import UnresolvedImport, closure


@pytest.fixture
def tree(tmp_path):
    """A script with a neighbour, and two shared roots: one flat, one of packages."""

    def write(files: dict[str, str]):
        for name, text in files.items():
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        return closure(
            tmp_path / "role/app.py",
            (tmp_path / "flat", tmp_path / "packages"),
            installed=("flask",),
        )

    return write


def test_a_script_ships_with_every_module_its_imports_reach(tree):
    found = tree(
        {
            "role/app.py": (
                "import json\nimport neighbour\nfrom client import get\nimport flask.json\n"
            ),
            "role/neighbour.py": "def late():\n    from lib import codes, names\n",
            "role/unused.py": "",
            "flat/client.py": "import connect\n",
            "flat/connect.py": "from urllib.request import urlopen\n",
            "packages/lib/codes.py": "",
            "packages/lib/names.py": "",
        }
    )

    assert next(iter(found)) == "app.py"
    assert set(found) == {
        "app.py",
        "neighbour.py",
        "client.py",
        "connect.py",
        "lib/codes.py",
        "lib/names.py",
    }


@pytest.mark.parametrize(
    ("line", "named"),
    [
        ("import requests", "requests"),
        ("from lib import codes, missing", "lib.missing"),
        ("from lib.missing import CODE", "lib.missing.CODE"),
        ("from .neighbour import x", "neighbour.x"),
    ],
)
def test_an_import_that_would_not_ship_is_refused(tree, line, named):
    with pytest.raises(UnresolvedImport, match=f"app.py imports {named}, "):
        tree(
            {
                "role/app.py": line + "\n",
                "role/neighbour.py": "x = 1\n",
                "packages/lib/codes.py": "",
            }
        )
