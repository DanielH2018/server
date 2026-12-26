"""Every apt install on a CI runner happens after the setup action adds its fallback mirror.

The runner's apt sources list only ubuntu.com hosts, so a DNS outage there failed all six pytest
shards at their `age` install. `.github/actions/setup` appends a kernel.org mirror as
its first step, which helps only a step that runs after it.

Run: uv run pytest tests/repo/ci_workflows/test_ci_apt_fallback_mirror.py
"""

from _helpers import REPO
from _workflow_rows import SETUP_ACTION, jobs, load, runs, steps

SETUP = "$/.github/actions/setup"
WORKFLOWS = REPO / ".github" / "workflows"
# (workflow, job) pairs the census must find, so a reshaped workflow cannot pass empty.
KNOWN_APT_JOBS = {
    ("ci.yml", "pytest"),
    ("pytest-sweep.yml", "sweep"),
    ("flux-deletion-drill.yml", "drill"),
}
# The composite action that installs age and apt-utils for the pytest legs and the sweep.
PYTEST_TOOLS = "$/.github/actions/pytest-tools"


def _runs_apt(step: dict) -> bool:
    """Whether the step installs from the runner's apt sources."""
    if str(step.get("uses", "")) == PYTEST_TOOLS:
        return True
    run = runs(step)
    # apt inside `docker run` reads the container's sources, which the runner's list never reaches.
    return "apt-get" in run and "docker run" not in run


def apt_steps_before_setup(job: dict) -> list[str]:
    """The names of a job's runner-side apt steps that no earlier step gives the fallback."""
    found = []
    for step in steps(job):
        if str(step.get("uses", "")) == SETUP:
            return found
        if _runs_apt(step):
            found.append(
                str(step.get("name") or step.get("uses") or step["run"].splitlines()[0])
            )
    return found


def _apt_jobs() -> dict[tuple[str, str], dict]:
    return {
        (path.name, name): job
        for path in sorted(WORKFLOWS.glob("*.yml"))
        for name, job in jobs(load(path.relative_to(REPO))).items()
        if any(_runs_apt(step) for step in steps(job))
    }


def test_the_fallback_mirror_is_the_setup_actions_first_step():
    first = load(SETUP_ACTION)["runs"]["steps"][0]
    assert first["env"]["MIRRORS"] == "/etc/apt/apt-mirrors.txt"
    assert "https://mirrors.edge.kernel.org/ubuntu/" in first["run"]
    assert "if" not in first, "the fallback must apply whichever inputs a job passes"


def test_every_runner_apt_install_follows_the_setup_action():
    found = _apt_jobs()
    assert KNOWN_APT_JOBS <= set(found), f"census lost {KNOWN_APT_JOBS - set(found)}"
    problems = {
        key: early
        for key, job in found.items()
        if (early := apt_steps_before_setup(job))
    }
    assert not problems, f"apt runs before {SETUP} adds the fallback mirror: {problems}"


def test_apt_before_setup_is_flagged():
    job = {
        "steps": [
            {"name": "age", "run": "sudo apt-get install -y age"},
            {"uses": SETUP},
        ]
    }
    assert apt_steps_before_setup(job) == ["age"]
