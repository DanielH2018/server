"""Which floor changes a Renovate PR may land without approval, judged on what the files hold.

Each case edits the tracked `uv.lock` and `pyproject.toml`, so the rule is held to the files it
judges. A routine change and each way to break it are one table.

Run: uv run pytest hosts/components/renovate-agent/tests/test_renovate_routine.py
"""

import json
import re
import tomllib
from datetime import UTC, datetime, timedelta

import pytest
import renovate_floor as floor
from _helpers import REPO
from deploy_tools.land_lib import policy

COMPONENT = REPO / "hosts" / "components" / "renovate-agent"
FLOOR_FILE = COMPONENT / "files" / "t2-approval-floor"
FLOOR = floor.read_floor(str(FLOOR_FILE))
LOCK = (REPO / "uv.lock").read_text()
PYPROJECT = (REPO / "pyproject.toml").read_text()
NOW = datetime(2030, 1, 31, tzinfo=UTC)
AGED = NOW - timedelta(days=floor.SOAK_DAYS)
FRESH = AGED + timedelta(minutes=1)
IMAGE_FILE = "k8s/roles/homelab-mcp/templates/Dockerfile.j2"


def _bumped(lock: str, name: str, uploaded: datetime = AGED) -> str:
    """`lock` with `name` at version 99, each of its files uploaded at `uploaded`."""
    start = lock.index(f'[[package]]\nname = "{name}"\n')
    end = lock.find("\n[[package]]\n", start + 1)
    entry = lock[start:end] if end > 0 else lock[start:]
    stamp = uploaded.isoformat().replace("+00:00", "Z")
    new = re.sub(r'(?m)^version = "[^"]+"$', 'version = "99"', entry, count=1)
    new = re.sub(r'upload-time = "[^"]+"', f'upload-time = "{stamp}"', new)
    assert new != entry
    return lock.replace(entry, new)


def _repinned(text: str, name: str) -> str:
    new = re.sub(rf'"({name}(?:\[\w+\])?)==[^"]+"', r'"\1==99"', text)
    assert new != text
    return new


def _problems(
    lock: str = LOCK,
    pyproject: str = PYPROJECT,
    paths: tuple[str, ...] = ("uv.lock", "pyproject.toml"),
) -> list[str]:
    files = [{"status": "modified", "filename": path} for path in paths]
    heads = {"uv.lock": lock, "pyproject.toml": pyproject}
    bases = {"uv.lock": LOCK, "pyproject.toml": PYPROJECT}
    routine = floor.Routine(lambda path: (bases[path], heads[path]), NOW, soaked=False)
    return routine.problems(files, floor.floor_hits(files, FLOOR))


def test_a_soaked_bump_of_a_development_tool_is_routine():
    assert _problems(_bumped(LOCK, "ruff"), paths=("uv.lock",)) == []
    assert _problems(_bumped(LOCK, "rumdl"), _repinned(PYPROJECT, "rumdl")) == []


@pytest.mark.parametrize(
    "lock, pyproject, names",
    [
        (
            _bumped(LOCK, "ruff", FRESH),
            PYPROJECT,
            "ruff 99 is too new until 2030-01-31",
        ),
        (_bumped(LOCK, "pyyaml"), PYPROJECT, "pyyaml 99 runs with the deploy"),
        (_bumped(LOCK, "pydantic-core"), PYPROJECT, "pydantic-core 99 runs with"),
        (
            _bumped(LOCK, "ruff").replace(
                "https://files.pythonhosted.org/", "https://x/"
            ),
            PYPROJECT,
            "does not come from PyPI",
        ),
        (
            re.sub(r"rev=\w+", "rev=" + "a" * 40, LOCK).replace("#", "#b"),
            PYPROJECT,
            "claude-worktree 0.1.0 does not come from PyPI",
        ),
        (
            LOCK.replace("revision = ", "revision = 9"),
            PYPROJECT,
            "more than development",
        ),
        (
            re.sub(r', upload-time = "[^"]+"', "", _bumped(LOCK, "ruff")),
            PYPROJECT,
            "cannot be judged: KeyError",
        ),
        ("[[package", PYPROJECT, "cannot be judged: TOMLDecodeError"),
        (
            LOCK,
            PYPROJECT.replace('build-backend = "uv_build"', 'build-backend = "x"'),
            "more than the version",
        ),
        (
            LOCK,
            re.sub(r'rev = "\w+"', 'rev = "main"', PYPROJECT),
            "more than the version",
        ),
        (
            LOCK,
            PYPROJECT.replace('"zizmor>=1.0"', '"zizmor>=1.0", "x==1"'),
            "more than",
        ),
    ],
    ids=[
        "too new",
        "a runtime dependency",
        "a dependency of a runtime dependency",
        "a file from another host",
        "a git revision",
        "the lock's own settings",
        "no upload time",
        "an unreadable lock",
        "the build backend",
        "a package source",
        "an added package",
    ],
)
def test_a_python_change_that_is_not_routine_needs_approval(lock, pyproject, names):
    problems = _problems(lock, pyproject)
    assert any(names in problem for problem in problems), problems


def test_one_sensitive_path_makes_a_routine_pr_need_approval():
    lock = _bumped(LOCK, "ruff")
    assert _problems(lock, paths=("uv.lock", ".github/workflows/ci.yml")) == [
        ".github/workflows/ci.yml is on the approval floor"
    ]


def test_a_floor_path_that_is_not_modified_in_place_needs_approval():
    files = [{"status": "removed", "filename": "uv.lock"}]
    routine = floor.Routine(lambda path: (LOCK, LOCK), NOW, soaked=True)
    assert routine.problems(files, ["uv.lock"]) == ["uv.lock is on the approval floor"]


def _base_image(old: str, new: str, soaked: bool = True) -> list[str]:
    patch = f"@@ -1,3 +1,3 @@\n # why\n-{old}\n+{new}\n WORKDIR /app"
    files = [{"status": "modified", "filename": IMAGE_FILE, "patch": patch}]
    routine = floor.Routine(lambda path: ("", ""), NOW, soaked)
    return routine.problems(files, floor.floor_hits(files, FLOOR))


def test_only_a_soaked_digest_bump_of_the_mcp_base_image_is_routine():
    (line,) = re.findall(r"(?m)^FROM .+$", (REPO / IMAGE_FILE).read_text())
    moved = re.sub(r"sha256:\w+", "sha256:" + "a" * 64, line)
    assert _base_image(line, moved) == []
    assert "no passed soak" in _base_image(line, moved, soaked=False)[0]
    for other in (moved.replace("-slim", ""), moved.replace("python", "x/python")):
        assert "more than its base image's digest" in _base_image(line, other)[0]


def test_a_lander_that_reads_the_floor_file_still_refuses_a_routine_change():
    """The exemption is Renovate's alone: `LAND_APPROVAL_PATHS` readers get none of it."""
    entries = policy.read_approval_paths(str(FLOOR_FILE))
    agents = COMPONENT.parent / "claude-code/templates/claude-land-approval-paths.j2"
    paths = ["uv.lock", "pyproject.toml", IMAGE_FILE]
    files = [policy.parse_file({"filename": p, "status": "modified"}) for p in paths]
    assert policy.approval_hits(files, entries) == paths
    assert policy.approval_hits(files, policy.read_approval_paths(str(agents))) == [
        "uv.lock",
        "pyproject.toml",
    ]


def test_every_writer_of_the_lock_waits_out_the_landers_soak():
    """A PR that carried a younger package would only be refused."""
    uv = tomllib.loads(PYPROJECT)["tool"]["uv"]
    rules = json.loads((REPO / "renovate.json").read_text())["packageRules"]
    ages = {
        r.get("minimumReleaseAge")
        for r in rules
        if r.get("matchManagers") == ["pep621"]
    }
    assert {uv["exclude-newer"]} == ages == {f"{floor.SOAK_DAYS} days"}
