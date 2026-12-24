"""Remember which promtool rule-test files passed, so a later run can skip them.

An entry is keyed on the content of everything that decides a verdict: the test file, each rule
file its `rule_files` names, the splitter (`rule_test_parts.py`) and what `promtool --version`
prints. No path is in the key, so every worktree of a clone shares the entries.

An entry is a file named after its key that holds its key. A file holding anything else, such as
a half-written one, is not a pass. An entry no run has used for `UNUSED_DAYS` is deleted.

Every failure to read or write an entry means "run the test", never an error.
"""

import contextlib
import hashlib
import json
import os
import time
from collections.abc import Callable
from pathlib import Path

import yaml

from lib import yaml_fast
from validate.validate_lib import rule_test_parts

UNUSED_DAYS = 14


class RuleTestPasses:
    """The rule-test files that passed `promtool test rules`, kept in one directory.

    Call `has_passed` on a test file before running it, and `remember` on the same instance once
    all of it passed.
    """

    def __init__(
        self,
        root: Path,
        run: Callable[[list[str]], tuple[int, str]],
        splitter: Path = Path(rule_test_parts.__file__),
    ) -> None:
        """Open the store and delete the entries no run has used for `UNUSED_DAYS`.

        Args:
            root: The store's own directory, created when the first pass is remembered.
            run: Runs one `alert_tools.sh` argv and returns its exit code and output. When it
                cannot name promtool's version, nothing reads as passed or is remembered.
            splitter: The module that splits a test file into parts.
        """
        self._root = root
        self._splitter = splitter
        code, version = run(["promtool", "--version"])
        self._promtool = version.strip() if code == 0 else ""
        self._looked_up: dict[Path, str | None] = {}
        oldest = time.time() - UNUSED_DAYS * 86400
        for entry in root.glob("*"):
            with contextlib.suppress(OSError):
                if entry.stat().st_mtime < oldest:
                    entry.unlink()

    def has_passed(self, test_file: Path) -> bool:
        """Whether `test_file` passed with the content its inputs have."""
        key = self._looked_up[test_file] = self._key(test_file)
        if key is None:
            return False
        entry = self._root / key
        try:
            if entry.read_bytes() != key.encode():
                return False
        except OSError:
            return False
        with contextlib.suppress(OSError):
            os.utime(entry)
        return True

    def remember(self, test_file: Path) -> None:
        """Record that every test group of `test_file` passed.

        Records nothing when an input changed since `has_passed` read it, because the run may
        have tested either content.
        """
        key = self._looked_up.get(test_file)
        if key is None or key != self._key(test_file):
            return
        with contextlib.suppress(OSError):
            self._root.mkdir(parents=True, exist_ok=True)
            (self._root / key).write_text(key)

    def _key(self, test_file: Path) -> str | None:
        """The key of `test_file`'s inputs, or None when one cannot be read.

        A `rule_files` glob is None too, because no file has the pattern as its name.
        """
        if not self._promtool:
            return None
        try:
            source = test_file.read_bytes()
            doc = yaml_fast.safe_load(source.decode())
            rule_files = doc.get("rule_files") if isinstance(doc, dict) else None
            if not isinstance(rule_files, list):
                return None
            inputs = [
                source,
                self._splitter.read_bytes(),
                *((test_file.parent / str(name)).read_bytes() for name in rule_files),
            ]
        except OSError, UnicodeDecodeError, yaml.YAMLError:
            return None
        digests = [hashlib.sha256(content).hexdigest() for content in inputs]
        return hashlib.sha256(
            json.dumps([self._promtool, *digests]).encode()
        ).hexdigest()
