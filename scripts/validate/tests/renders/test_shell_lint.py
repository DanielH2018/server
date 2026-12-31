"""Tests for scripts/validate/validate_lib/shell_lint.py, the lint of rendered shell scripts.

Run: uv run pytest scripts/validate/tests/renders/test_shell_lint.py
"""

import pytest

from lib.proc_testing import fake_bin
from validate.validate_lib.shell_lint import is_shell, shell_errors

CLEAN = b'#!/bin/bash\nset -euo pipefail\necho "ok"\n'
UNQUOTED = b"#!/bin/bash\nfoo=$(ls)\necho $foo\n"
UNCLOSED = b"#!/bin/bash\nif true; then\n"


@pytest.mark.parametrize(
    ("first_line", "expected"),
    [
        ("#!/bin/sh", True),
        ("#!/usr/bin/env bash", True),
        ("#!/bin/bash -e", True),
        ("#!/usr/bin/env -S uv run --script", False),
        ("#!/usr/bin/python3", False),
        ("[Unit]", False),
    ],
)
def test_the_first_line_tells_a_shell_script(first_line, expected):
    assert is_shell(f"{first_line}\necho sh\n".encode()) is expected


def test_each_finding_is_named_by_the_script_that_has_it():
    """One shellcheck process over many files must blame only the dirty ones."""
    errors = shell_errors({"clean": CLEAN, "dirty": UNQUOTED, "broken": UNCLOSED})
    assert set(errors) == {"dirty", "broken"}
    assert errors["dirty"].startswith("shellcheck: 3:6: note: Double quote")
    assert errors["broken"].startswith("bash -n: ")


def test_an_upstream_script_gets_the_syntax_check_alone():
    scripts = {"dirty": UNQUOTED, "broken": UNCLOSED}
    assert set(shell_errors(scripts, upstream=scripts)) == {"broken"}


def test_a_shellcheck_that_names_no_file_blames_every_script(tmp_path):
    """A shellcheck that exits non-zero without a parseable finding (a bad flag, a crash) must
    not read as a clean sweep."""
    tools = fake_bin(tmp_path, shellcheck="#!/bin/sh\nexit 3\n")
    errors = shell_errors({"a": CLEAN}, which=lambda name: str(tools / name))
    assert errors == {"a": "shellcheck: exited 3"}


def test_a_missing_shellcheck_is_flagged():
    errors = shell_errors({"a": CLEAN}, which=lambda _name: None)
    assert "shellcheck not found on PATH" in errors["a"]
