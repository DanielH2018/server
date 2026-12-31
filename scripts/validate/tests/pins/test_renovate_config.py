"""`scripts/validate/renovate_config.sh` installs a day-old Renovate and runs each check once.

A release published minutes ago can name a version npm cannot serve yet, so the install asks
only for day-old ones. A failed install is tried three times, and a failed check is final. `npm`,
the installed `renovate-config-validator` and `renovate`, `uv` and `sleep` are faked on PATH; each
records its calls to a log the assertions read.

Run: uv run pytest scripts/validate/tests/pins/test_renovate_config.py
"""

from pathlib import Path

import os
import shutil

import pytest

from lib.proc_testing import fake_bin, path_with
from lib.proc_testing import run as launch
from lib.repo_paths import REPO

SCRIPT = REPO / "scripts" / "validate" / "renovate_config.sh"

# Exits NPM_EXIT when that is non-zero, for the first NPM_FAILS calls, and otherwise "installs" a validator stub whose exit
# code is VALIDATOR_EXIT and a renovate stub whose exit code is RENOVATE_EXIT. Records every call.
FAKE_NPM = """#!/usr/bin/env bash
set -euo pipefail
echo "npm $*" >> "$CALL_LOG"
if [ "${NPM_EXIT:-0}" -ne 0 ] && [ "$(grep -c '^npm ' "$CALL_LOG")" -le "$NPM_FAILS" ]; then
  echo "npm error $NPM_ERROR" >&2
  exit "$NPM_EXIT"
fi
prefix=""
while [ $# -gt 0 ]; do
  if [ "$1" = "--prefix" ]; then prefix="$2"; shift; fi
  shift
done
mkdir -p "$prefix/node_modules/.bin"
cat > "$prefix/node_modules/.bin/renovate-config-validator" <<EOF
#!/usr/bin/env bash
echo "validator \\$*" >> "$CALL_LOG"
exit ${VALIDATOR_EXIT:-0}
EOF
cat > "$prefix/node_modules/.bin/renovate" <<EOF
#!/usr/bin/env bash
echo "renovate \\$* config_file=\\${RENOVATE_CONFIG_FILE:-unset}" >> "$CALL_LOG"
exit ${RENOVATE_EXIT:-0}
EOF
chmod +x "$prefix/node_modules/.bin/renovate-config-validator" "$prefix/node_modules/.bin/renovate"
"""

FAKE_UV = """#!/usr/bin/env bash
echo "uv $*" >> "$CALL_LOG"
exit "${UV_EXIT:-0}"
"""


FAKE_SLEEP = """#!/usr/bin/env bash
echo "sleep $*" >> "$CALL_LOG"
"""


@pytest.fixture
def sandbox(tmp_path):
    fake_bin(tmp_path / "bin", npm=FAKE_NPM, uv=FAKE_UV, sleep=FAKE_SLEEP)
    shutil.copy2(SCRIPT, tmp_path / "renovate_config.sh")
    (tmp_path / "renovate.json").write_text("{}\n")
    return tmp_path


def run(
    sandbox: Path,
    *checks: str,
    npm_exit: int = 0,
    npm_fails: int = 99,
    npm_error: str = "code ETARGET",
    validator_exit: int = 0,
    renovate_exit: int = 0,
    uv_exit: int = 0,
):
    env = dict(os.environ)
    env["PATH"] = path_with(sandbox / "bin", env=env)
    env["CALL_LOG"] = str(sandbox / "calls.log")
    env["NPM_EXIT"] = str(npm_exit)
    env["NPM_FAILS"] = str(npm_fails)
    env["NPM_ERROR"] = npm_error
    env["VALIDATOR_EXIT"] = str(validator_exit)
    env["RENOVATE_EXIT"] = str(renovate_exit)
    env["UV_EXIT"] = str(uv_exit)
    env["RUNNER_TEMP"] = str(sandbox / "tmp")
    env.pop("RENOVATE_CONFIG_FILE", None)
    return launch([str(sandbox / "renovate_config.sh"), *checks], cwd=sandbox, env=env)


def calls(sandbox: Path) -> list[str]:
    log = sandbox / "calls.log"
    return log.read_text().splitlines() if log.exists() else []


def test_the_install_takes_only_day_old_releases(sandbox):
    result = run(sandbox, "validate")
    assert result.returncode == 0, result.stderr
    npm, validator = calls(sandbox)
    assert "--min-release-age=1" in npm.split()
    assert validator == "validator --strict renovate.json"


def test_an_install_that_fails_twice_and_then_works_runs_the_check(sandbox):
    result = run(sandbox, "validate", npm_exit=1, npm_fails=2)
    assert result.returncode == 0, result.stderr
    ran = [c.split()[0] for c in calls(sandbox)]
    assert ran == ["npm", "sleep", "npm", "sleep", "npm", "validator"]


@pytest.mark.parametrize(
    ("error", "tries"),
    [
        pytest.param("code ETARGET", 3, id="a-version-npm-cannot-serve-yet"),
        pytest.param("code EBADENGINE", 1, id="an-unsupported-node"),
    ],
)
def test_an_install_that_keeps_failing_runs_no_check(sandbox, error, tries):
    result = run(sandbox, "validate", npm_exit=1, npm_error=error)
    assert result.returncode == 1
    ran = [c.split()[0] for c in calls(sandbox)]
    assert ran.count("npm") == tries
    assert set(ran) <= {"npm", "sleep"}


def test_a_validation_failure_is_the_exit_code(sandbox):
    result = run(sandbox, "validate", validator_exit=2)
    assert result.returncode == 2


def test_a_red_checker_fails_the_extract_which_reads_the_config_once(sandbox):
    """A RENOVATE_CONFIG_FILE beside the repository's renovate.json reports every dep twice."""
    result = run(sandbox, "extract", uv_exit=1)
    assert result.returncode == 1, result.stderr
    renovate, checker = [c for c in calls(sandbox) if not c.startswith("npm ")]
    report = sandbox / "tmp" / "renovate-extract.json"
    assert renovate.endswith(f"--report-path={report} config_file=unset")
    assert checker.endswith(f"renovate_extract.py check {report}")


def test_a_failed_extract_is_final_and_skips_the_checker(sandbox):
    result = run(sandbox, "extract", renovate_exit=3)
    assert result.returncode == 3
    assert not any(c.startswith("uv ") for c in calls(sandbox))


def test_no_check_named_runs_both_after_one_install(sandbox):
    result = run(sandbox)
    assert result.returncode == 0, result.stderr
    ran = [c.split()[0] for c in calls(sandbox)]
    assert ran == ["npm", "validator", "renovate", "uv"]
