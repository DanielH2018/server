"""type_check.py checks the files a change can affect, and the whole project when it must.

Run: uv run pytest scripts/dev/tests/ci/test_type_check.py
"""

import pytest
from dev import type_check
from lib.git_testing import git, init_repo

_CONFIG = """
[tool.pyright]
include = ["pkg", "tests"]
exclude = ["**/__pycache__", "pkg/vendored"]
extraPaths = ["pkg/lib"]
"""
_FILES = {
    "pyproject.toml": _CONFIG,
    "README.md": "x\n",
    "pkg/lib/core.py": "X = 1\n",
    "pkg/user.py": "from core import X\n",
    "pkg/user_of_user.py": "import pkg.user\n",
    "pkg/apart.py": "import json\n",
    "pkg/apart_too.py": "import json\n",
    "pkg/lonely.py": "Y = 1\n",
    "pkg/other.py": "Z = 1\n",
    "pkg/vendored/copy.py": "from core import X\n",
    "outside/script.py": "from core import X\n",
}


@pytest.fixture
def repo(tmp_path):
    init_repo(tmp_path)
    for path, text in _FILES.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text)
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "base")
    return tmp_path


def test_a_changed_module_selects_every_file_that_imports_it_in_turn(repo):
    """A type error can surface in a file the commit never touched."""
    (repo / "pkg/lib/core.py").write_text("X = 'one'\n")
    assert type_check.selection("HEAD", repo) == [
        "pkg/lib/core.py",
        "pkg/user.py",
        "pkg/user_of_user.py",
    ]


def test_a_deleted_module_selects_its_importers(repo):
    git(repo, "rm", "-q", "pkg/user.py")
    assert type_check.selection("HEAD", repo) == ["pkg/user_of_user.py"]


@pytest.mark.parametrize(
    "edit",
    [
        {},
        {"pyproject.toml": _CONFIG + 'pythonVersion = "3.15"\n'},
        {
            "pkg/lib/core.py": "X = 2\n",
            "pkg/lonely.py": "Y = 2\n",
            "pkg/other.py": "Z = 2\n",
        },
    ],
    ids=["clean-tree", "configuration", "most-of-the-files"],
)
def test_the_whole_project_is_checked(repo, edit):
    for path, text in edit.items():
        (repo / path).write_text(text)
    assert type_check.selection("HEAD", repo) is None


@pytest.mark.parametrize(
    ("edit", "checked"),
    [
        ({"pkg/lib/core.py": "X = 2\n"}, ["pkg/lib/core.py"]),
        ({"pyproject.toml": _CONFIG + 'pythonVersion = "3.15"\n'}, []),
        ({}, None),
    ],
    ids=["shared-module", "configuration", "clean-tree"],
)
def test_a_commit_checks_only_the_files_it_changes(repo, edit, checked):
    for path, text in edit.items():
        (repo / path).write_text(text)
    assert type_check.selection("HEAD", repo, importers_too=False) == checked


def test_the_real_tree_s_shared_module_reaches_its_known_readers():
    """Non-vacuity over the real project: an import by each kind of root is found."""
    sources, roots = type_check.project()
    found = type_check.affected(["scripts/lib/repo_paths.py"], sources, roots)
    assert {
        "scripts/dev/type_check.py",
        "tests/render_share.py",
        "scripts/dev/tests/ci/test_repo_guards.py",
    } <= found
