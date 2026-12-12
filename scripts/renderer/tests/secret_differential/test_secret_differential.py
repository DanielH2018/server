"""The differential harness counts a case the head stops refusing, and only such a case.

Run: uv run pytest scripts/renderer/tests/secret_differential/test_secret_differential.py
"""

import shutil
from pathlib import Path

import matrix_z
import pytest
import secret_differential

from lib.repo_paths import REPO

CHECKOUT = REPO / "scripts"
# The class-body refusal of a `match` capture, which matrix z's `cls_match_text_upper` binds.
CLASS_BODY_CAPTURE = "                    if in_class_body(node, self.parent):\n"


@pytest.fixture
def loosened(tmp_path: Path) -> Path:
    """A copy of the checkout's renderer whose check lets a class body capture a secret."""
    shutil.copytree(
        CHECKOUT / "renderer",
        tmp_path / "renderer",
        ignore=shutil.ignore_patterns("tests", "__pycache__"),
    )
    uses = tmp_path / "renderer" / "builders" / "secret_uses.py"
    source = uses.read_text()
    assert source.count(CLASS_BODY_CAPTURE) == 1
    uses.write_text(
        source.replace(CLASS_BODY_CAPTURE, "                    if False:\n")
    )
    return tmp_path


def test_a_planted_loosening_is_counted_as_opened(loosened: Path) -> None:
    scores = secret_differential.compare(CHECKOUT, loosened, ["z"])

    assert list(scores["z"].opened) == ["cls_match_text_upper"]
    assert not scores["z"].errors


def test_a_check_compared_with_itself_opens_nothing() -> None:
    scores = secret_differential.compare(CHECKOUT, CHECKOUT, ["z"])

    assert not scores["z"].opened
    assert not scores["z"].errors
    assert scores["z"].both and scores["z"].neither


def test_a_case_the_check_cannot_parse_is_an_error() -> None:
    cases = {**matrix_z.CASES, "unparsable": "def manifests(ctx):\n    return ("}
    results = secret_differential.check(CHECKOUT, cases)

    score = secret_differential.score(results, results)

    assert list(score.errors) == ["unparsable"]
    assert score.total == len(cases)


def test_the_command_compares_two_revisions(capsys: pytest.CaptureFixture[str]) -> None:
    code = secret_differential.main(["HEAD", "HEAD", "--matrix", "z"])

    lines = capsys.readouterr().out.splitlines()
    assert code == 0
    assert lines[0].endswith(": 0 master-refuses/pr-passes, 0 errors")
    assert lines[1].startswith("z: total 16 errors 0 master-refuses/pr-passes 0 ")
