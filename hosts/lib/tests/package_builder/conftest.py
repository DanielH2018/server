"""The `lab` fixture: a fake origin, state and config directory, and GitHub for one builder run."""

import pytest
from test_host_package_builder import FPR, FakeGitHub, Origin


@pytest.fixture
def lab(tmp_path):
    origin = Origin(tmp_path / "origin")
    state = tmp_path / "state"
    (state / "staged").mkdir(parents=True)
    etc = tmp_path / "etc"
    etc.mkdir()
    (etc / "archive-key.fpr").write_text(FPR + "\n")
    github = FakeGitHub()
    return origin, state, etc, github
