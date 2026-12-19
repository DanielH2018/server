"""The restore script a new-major Postgres instance sources on its first start.

Each test sources the real script under bash, with fake `psql`, `pg_dumpall` and `pg_isready`
binaries on PATH, because no Postgres runs here.

Run: uv run pytest scripts/renderer/tests/manifests/test_pg_restore_from_old.py
"""

import os
import subprocess
from pathlib import Path

import pytest

from lib.proc_testing import fake_bin, run
from lib.repo_paths import REPO
from renderer.builders import postgres

SCRIPT = REPO / postgres.RESTORE_SCRIPT

FAKE_PSQL = """\
#!/bin/bash
# Queries answer from FAKE_<KIND> (newline-separated); a restore reads stdin and prints
# FAKE_RESTORE_ERR to stderr.
sql=""
db=""
while [[ $# -gt 0 ]]; do
  case $1 in
    -c) sql=$2; shift ;;
    -d) db=$2; shift ;;
  esac
  shift
done
if [[ -z "$sql" ]]; then
  cat >/dev/null
  printf '%s' "$FAKE_RESTORE_ERR" >&2
  exit 0
fi
case $sql in
  *pg_roles*) printf '%s\\n' "$FAKE_ROLES" ;;
  *pg_database*) printf '%s\\n' "$FAKE_DATABASES" ;;
  *pg_extension*) printf '%s\\n' "$FAKE_EXTENSIONS" | sed -n "s/^$db|/$db|/p" ;;
  *pg_tables*) printf '%s\\n' "$FAKE_TABLES" ;;
  *count*) printf '%s\\n' "$FAKE_ROWS" ;;
esac
"""

DUMP_ENV = {
    "FAKE_ROLES": "airflow\nwarehouse_reader\nwarehouse_writer",
    "FAKE_DATABASES": "airflow\nwarehouse",
    "FAKE_EXTENSIONS": "airflow|plpgsql\nwarehouse|plpgsql",
    "FAKE_TABLES": "public.runs",
    "FAKE_ROWS": "7",
}
ALLOWED_ERRORS = (
    'psql:<stdin>:12: ERROR:  role "airflow" already exists\n'
    'psql:<stdin>:40: ERROR:  database "airflow" already exists\n'
)


STUBS = {
    "psql": FAKE_PSQL,
    "pg_dumpall": "#!/bin/bash\necho 'CREATE ROLE airflow;'\n",
    "pg_isready": "exit 0\n",
}


def _bash(
    tmp_path: Path,
    body: str,
    env: dict[str, str],
    stubs: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run `body` under bash with the fake binaries, `stubs` overriding the defaults."""
    (tmp_path / "pgdata").mkdir(exist_ok=True)
    bin_dir = fake_bin(tmp_path / "bin", **{**STUBS, **(stubs or {})})
    run_env = {
        **os.environ,
        "POSTGRES_USER": "airflow",
        "POSTGRES_DB": "airflow",
        "POSTGRES_PASSWORD": "pw",
        "PGDATA": str(tmp_path / "pgdata"),
        "PG_RESTORE_MARKER": postgres.RESTORE_MARKER,
        "PG_RESTORE_SOURCE_HOST": "airflow-postgres",
        **env,
    }
    return run(["bash", "-c", body], env=run_env, stub_bin=bin_dir)


def _compare(tmp_path: Path, old: dict[str, str], new: dict[str, str]):
    """`pg_compare` over one fact directory per instance, each file written from a dict."""
    for side, facts in (("old", old), ("new", new)):
        directory = tmp_path / side
        directory.mkdir()
        for kind, text in facts.items():
            (directory / kind).write_text(text)
    body = f'source "{SCRIPT}"; pg_compare "{tmp_path}/old" "{tmp_path}/new"'
    return _bash(tmp_path, body, {"PG_RESTORE_FUNCTIONS_ONLY": "1"})


FACTS = {
    "roles": "airflow\nwarehouse_writer\n",
    "databases": "airflow\nwarehouse\n",
    "extensions": "airflow|plpgsql\nwarehouse|plpgsql\n",
    "counts": "airflow|public.log|10\nwarehouse|public.hourly|24\n",
}
MISMATCHES = {
    "roles": "airflow\n",
    "databases": "airflow\n",
    "extensions": "airflow|plpgsql\nwarehouse|plpgsql\nwarehouse|timescaledb\n",
    "counts": "airflow|public.log|10\nwarehouse|public.hourly|23\n",
}


def test_instances_with_the_same_facts_compare_equal(tmp_path):
    result = _compare(tmp_path, FACTS, FACTS)

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("kind", sorted(MISMATCHES))
def test_one_differing_kind_of_fact_fails_the_comparison_and_names_it(tmp_path, kind):
    result = _compare(tmp_path, FACTS, {**FACTS, kind: MISMATCHES[kind]})

    assert result.returncode == 1
    assert f"the {kind} differ" in result.stderr
    assert result.stderr.count("differ") == 1


def _errors(tmp_path: Path, text: str) -> str:
    stderr = tmp_path / "restore.err"
    stderr.write_text(text)
    body = f'source "{SCRIPT}"; pg_unexpected_errors "{stderr}"'
    return _bash(tmp_path, body, {"PG_RESTORE_FUNCTIONS_ONLY": "1"}).stdout


def test_the_errors_the_image_causes_are_tolerated(tmp_path):
    assert _errors(tmp_path, ALLOWED_ERRORS + "NOTICE:  skipped\n") == ""


def test_any_other_error_is_reported(tmp_path):
    other = 'psql:<stdin>:90: ERROR:  extension "timescaledb" is not available\n'

    assert _errors(tmp_path, ALLOWED_ERRORS + other) == other


def _main(tmp_path: Path, **env: str) -> subprocess.CompletedProcess[str]:
    return _bash(tmp_path, f'source "{SCRIPT}"', {**DUMP_ENV, **env})


def _marker(tmp_path: Path) -> Path:
    return tmp_path / "pgdata" / postgres.RESTORE_MARKER


def test_a_matching_restore_removes_the_marker_and_logs_the_counts(tmp_path):
    result = _main(tmp_path, FAKE_RESTORE_ERR=ALLOWED_ERRORS)

    assert result.returncode == 0, result.stderr
    assert not _marker(tmp_path).exists()
    assert "airflow|public.runs|7" in result.stdout
    assert "warehouse|public.runs|7" in result.stdout


def test_a_restore_with_an_unexpected_error_leaves_the_marker(tmp_path):
    error = 'psql:<stdin>:3: ERROR:  syntax error at or near "BOGUS"\n'

    result = _main(tmp_path, FAKE_RESTORE_ERR=error)

    assert result.returncode == 1
    assert _marker(tmp_path).exists()
    assert "BOGUS" in result.stderr


def test_an_old_instance_that_never_answers_leaves_the_marker(tmp_path):
    stubs = {"pg_isready": "exit 2\n", "sleep": "exit 0\n"}

    result = _bash(tmp_path, f'source "{SCRIPT}"', {}, stubs)

    assert result.returncode == 1
    assert _marker(tmp_path).exists()
    assert "never accepted a connection" in result.stderr
