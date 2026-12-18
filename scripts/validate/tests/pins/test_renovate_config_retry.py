"""`scripts/validate/renovate_config.sh` retries the Renovate install, never a check.

The install fails for a few minutes after every Renovate npm publish (a tarball 404 on a
version `latest` already names), so it loops with a backoff. A check is the verdict, so it
runs once. `npm`, the installed `renovate-config-validator` and `renovate`, and `uv` are faked
on PATH; each records its calls to a log the assertions read.

Run: uv run pytest scripts/validate/tests/pins/test_renovate_config_retry.py
"""

from pathlib import Path

import os
import shutil

import pytest

from lib.proc_testing import fake_bin, path_with
from lib.proc_testing import run as launch
from lib.repo_paths import REPO

SCRIPT = REPO / "scripts" / "validate" / "renovate_config.sh"

# Fails until the call count reaches NPM_FAILURES, then "installs" a validator stub whose
# exit code is VALIDATOR_EXIT and a renovate stub whose exit code is RENOVATE_EXIT. Records
# every call so the tests can count attempts.
FAKE_NPM = """#!/usr/bin/env bash
set -euo pipefail
echo "npm $*" >> "$CALL_LOG"
count=$(grep -c '^npm ' "$CALL_LOG")
if [ -n "${NODE_RANGE:-}" ]; then
  echo "npm error code EBADENGINE" >&2
  echo "npm error notsup Required: node $NODE_RANGE" >&2
  exit 1
fi
if [ "$count" -le "${NPM_FAILURES:-0}" ]; then
  echo "npm error 404 Not Found - GET https://registry.npmjs.org/renovate/-/renovate-0.0.0.tgz" >&2
  exit 1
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
"""


@pytest.fixture
def sandbox(tmp_path):
    fake_bin(tmp_path / "bin", npm=FAKE_NPM, uv=FAKE_UV)
    shutil.copy2(SCRIPT, tmp_path / "renovate_config.sh")
    (tmp_path / "renovate.json").write_text("{}\n")
    return tmp_path


def run(
    sandbox: Path,
    *checks: str,
    npm_failures: int = 0,
    validator_exit: int = 0,
    renovate_exit: int = 0,
    attempts: int = 6,
    node_range: str = "",
):
    env = dict(os.environ)
    env["PATH"] = path_with(sandbox / "bin", env=env)
    env["CALL_LOG"] = str(sandbox / "calls.log")
    env["NPM_FAILURES"] = str(npm_failures)
    env["VALIDATOR_EXIT"] = str(validator_exit)
    env["RENOVATE_EXIT"] = str(renovate_exit)
    env["NODE_RANGE"] = node_range
    env["RENOVATE_INSTALL_ATTEMPTS"] = str(attempts)
    env["RENOVATE_INSTALL_BACKOFF"] = "0"
    env["RUNNER_TEMP"] = str(sandbox / "tmp")
    env.pop("RENOVATE_CONFIG_FILE", None)
    return launch([str(sandbox / "renovate_config.sh"), *checks], cwd=sandbox, env=env)


def calls(sandbox: Path) -> list[str]:
    log = sandbox / "calls.log"
    return log.read_text().splitlines() if log.exists() else []


def test_a_tarball_404_is_retried_and_the_validator_runs_once(sandbox):
    result = run(sandbox, "validate", npm_failures=2)
    assert result.returncode == 0, result.stderr
    recorded = calls(sandbox)
    assert sum(c.startswith("npm ") for c in recorded) == 3
    assert [c for c in recorded if c.startswith("validator ")] == [
        "validator --strict renovate.json"
    ]


def test_an_install_that_never_succeeds_stops_at_the_attempt_cap(sandbox):
    result = run(sandbox, "validate", npm_failures=99, attempts=3)
    assert result.returncode == 1
    recorded = calls(sandbox)
    assert sum(c.startswith("npm ") for c in recorded) == 3
    assert not any(c.startswith("validator ") for c in recorded)
    assert "did not install after 3 attempts" in result.stderr


def test_an_unsupported_node_stops_the_install_at_once_and_names_the_range(sandbox):
    result = run(sandbox, "extract", node_range="^24.22.3 || ^26.13.1")
    assert result.returncode == 1
    recorded = calls(sandbox)
    assert len(recorded) == 1 and "--engine-strict" in recorded[0]
    assert "Required: node ^24.22.3 || ^26.13.1" in result.stderr
    assert (
        "fnm exec --using=<version> -- scripts/validate/renovate_config.sh extract"
        in (result.stderr)
    )


def test_a_validation_failure_is_final_and_never_retried(sandbox):
    result = run(sandbox, "validate", validator_exit=2)
    assert result.returncode == 2
    recorded = calls(sandbox)
    assert sum(c.startswith("npm ") for c in recorded) == 1
    assert sum(c.startswith("validator ") for c in recorded) == 1


def test_extract_reads_the_config_once_and_hands_the_report_to_the_checker(sandbox):
    """A RENOVATE_CONFIG_FILE beside the repository's renovate.json reports every dep twice."""
    result = run(sandbox, "extract")
    assert result.returncode == 0, result.stderr
    report = sandbox / "tmp" / "renovate-extract.json"
    assert [c for c in calls(sandbox) if not c.startswith("npm ")] == [
        "renovate --platform=local --dry-run=extract --report-type=file "
        f"--report-path={report} config_file=unset",
        f"uv run python scripts/validate/renovate_extract.py check {report}",
    ]


def test_a_failed_extract_is_final_and_skips_the_checker(sandbox):
    result = run(sandbox, "extract", renovate_exit=3)
    assert result.returncode == 3
    assert not any(c.startswith("uv ") for c in calls(sandbox))


def test_no_check_named_runs_both_after_one_install(sandbox):
    result = run(sandbox)
    assert result.returncode == 0, result.stderr
    ran = [c.split()[0] for c in calls(sandbox)]
    assert ran == ["npm", "validator", "renovate", "uv"]


def test_an_unknown_check_is_a_usage_error_before_any_install(sandbox):
    result = run(sandbox, "lint")
    assert result.returncode == 64
    assert calls(sandbox) == []
