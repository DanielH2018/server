"""Every `k8s/roles/<role>/templates/...j2` path in the code trees names a tracked file.

A role's cutover to a builder deletes its manifest templates, and a comment that named one
keeps sending the reader to a file that is gone. `test_documented_paths_exist.py` reads only
line-numbered citations, so it never sees these. A full role-template path is a claim about
this tree, unlike a bare `rbac.yaml.j2`, which another role may still hold. Test modules and
their fixtures are skipped: they use such paths as input data, not as citations.
"""

import re
from collections.abc import Set
from pathlib import Path

from _helpers import REPO
from lib.facts.citations import tracked_files

_ROLE_TEMPLATE = re.compile(r"k8s/roles/[a-z0-9-]+/templates/[A-Za-z0-9_./-]+\.j2")
_TREES = ("k8s/", "hosts/", "scripts/")
_DATA = ("scripts/dev/affected_tests.json",)

TRACKED = tracked_files(REPO, _TREES)


def is_scanned(rel: str) -> bool:
    """Whether `rel` is a code-tree file whose role-template paths are citations."""
    parts = rel.split("/")
    return (
        rel.startswith(_TREES)
        and rel not in _DATA
        and "tests" not in parts
        and "fixtures" not in parts
    )


def dangling_template_paths(
    root: Path, paths: list[str], tracked: Set[str]
) -> list[str]:
    """Each role-template path in `paths` under `root` that names no tracked file."""
    dangling = []
    for rel in paths:
        text = (root / rel).read_text(errors="replace")
        for number, line in enumerate(text.splitlines(), start=1):
            for cited in _ROLE_TEMPLATE.findall(line):
                if cited not in tracked:
                    dangling.append(f"{rel}:{number}: {cited}")
    return dangling


def test_a_path_to_a_deleted_role_template_is_flagged(tmp_path):
    (tmp_path / "builder.py").write_text(
        "# k8s/roles/demo/templates/rbac.yaml.j2 grants it.\n"
        "# k8s/roles/demo/templates/config/app.yml.j2 holds it.\n"
    )
    tracked = {"builder.py", "k8s/roles/demo/templates/config/app.yml.j2"}
    assert dangling_template_paths(tmp_path, ["builder.py"], tracked) == [
        "builder.py:1: k8s/roles/demo/templates/rbac.yaml.j2"
    ]


def test_test_modules_and_fixtures_are_not_scanned():
    assert is_scanned("k8s/roles/demo/builder.py")
    assert not is_scanned("k8s/roles/demo/tests/test_demo.py")
    assert not is_scanned("hosts/components/demo/tests/fixtures/render.json")
    assert not is_scanned("docs/archive/plan.md")


def test_every_role_template_path_in_the_code_trees_resolves():
    scanned = sorted(p for p in TRACKED if is_scanned(p) and (REPO / p).is_file())
    assert dangling_template_paths(REPO, scanned, TRACKED) == []
