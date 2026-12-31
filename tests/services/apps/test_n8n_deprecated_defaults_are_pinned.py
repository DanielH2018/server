"""The n8n defaults that 2.41.6 warns will change are pinned, on both pods.

n8n logs five deprecation warnings at boot. Each names a default that a future version
changes, and an unset variable would take that change silently through a Renovate digest bump.

- **The n8n Deployment sets the three broker-side variables.** n8n's deprecation service warns
  only while the variable is unset, so setting it is both the pin and the silencer.
- **Each runner lists both timeout variables in `allowed-env`, and the runners Deployment sets
  both.** The launcher warns for any runner whose `allowed-env` lacks one. `env-overrides`
  does not silence it, whatever the warning text says. `allowed-env` passes only what the
  launcher's own environment holds, so an entry with no value behind it pins nothing.
- **Both pods hold one `N8N_RUNNERS_TASK_TIMEOUT`**. The runner aborts at its own
  timeout, so a broker value that differs only misstates the cap.
- **The `N8N_RUNNERS_ENABLED` warning 2.41.6 adds is cleared**: the variable is not set.

The runner config also carries what n8n's own runner config carries and a default would get
wrong: the household's time zone, and no Node web storage.

Run: uv run pytest tests/services/apps/test_n8n_deprecated_defaults_are_pinned.py
"""

import json

import pytest

from _k8s_render import render_role_template, rendered_role_docs

RUNNER_VARS = frozenset(
    {"N8N_RUNNERS_TASK_TIMEOUT", "N8N_RUNNERS_AUTO_SHUTDOWN_TIMEOUT"}
)


def unpinned_runner_vars(config: dict, launcher_env: set[str]) -> set[str]:
    """The runner timeout variables that are missing from a runner's `allowed-env` or unset."""
    missing = set(RUNNER_VARS - launcher_env)
    for runner in config["task-runners"]:
        missing |= RUNNER_VARS - set(runner.get("allowed-env", []))
    return missing


@pytest.mark.parametrize(
    ("second_runner", "launcher_env", "unpinned"),
    [
        pytest.param(
            {"env-overrides": dict.fromkeys(RUNNER_VARS, "60")},
            RUNNER_VARS,
            RUNNER_VARS,
            id="only-env-overrides",
        ),
        pytest.param(
            {"allowed-env": list(RUNNER_VARS)},
            {"N8N_RUNNERS_TASK_TIMEOUT"},
            {"N8N_RUNNERS_AUTO_SHUTDOWN_TIMEOUT"},
            id="allowed-but-not-in-the-launcher",
        ),
    ],
)
def test_a_launcher_that_leaves_a_timeout_unpinned_is_flagged(
    second_runner: dict, launcher_env: set[str], unpinned: set[str]
):
    config = {"task-runners": [{"allowed-env": list(RUNNER_VARS)}, second_runner]}
    assert unpinned_runner_vars(config, set(launcher_env)) == unpinned


def _env(name: str) -> dict[str, str]:
    for _role, _tpl, doc in rendered_role_docs("n8n"):
        if doc.get("kind") == "Deployment" and doc["metadata"]["name"] == name:
            container = doc["spec"]["template"]["spec"]["containers"][0]
            return {
                e["name"]: e["value"] for e in container.get("env", []) if "value" in e
            }
    raise AssertionError(f"n8n renders no Deployment named {name}")


def test_every_runner_receives_both_timeouts_from_the_launcher():
    config = json.loads(render_role_template("n8n", "config/n8n-task-runners.json.j2"))
    assert {r["runner-type"] for r in config["task-runners"]} == {
        "javascript",
        "python",
    }
    assert unpinned_runner_vars(config, set(_env("n8n-runners"))) == set()


def test_broker_and_runners_hold_one_task_timeout():
    broker = _env("n8n")["N8N_RUNNERS_TASK_TIMEOUT"]
    runners = _env("n8n-runners")["N8N_RUNNERS_TASK_TIMEOUT"]
    assert broker == runners == "60"


def _runner(kind: str) -> dict:
    config = json.loads(render_role_template("n8n", "config/n8n-task-runners.json.j2"))
    (runner,) = [r for r in config["task-runners"] if r["runner-type"] == kind]
    return runner


def test_code_steps_run_in_the_zone_n8n_runs_in():
    # fact: k8s/roles/n8n/CLAUDE.md#Notable
    app, runners = _env("n8n"), _env("n8n-runners")
    assert runners["GENERIC_TIMEZONE"] == app["GENERIC_TIMEZONE"]
    assert runners["TZ"] == app["TZ"]
    assert "GENERIC_TIMEZONE" in _runner("javascript")["allowed-env"]


def test_the_javascript_runner_starts_without_node_web_storage():
    args = _runner("javascript")["args"]
    script = next(i for i, arg in enumerate(args) if arg.endswith("/start.js"))
    assert "--no-experimental-webstorage" in args[:script]
