"""cli.py's command line, and the config faults main() reports instead of raising at import.

The pod runs `python /app/cli.py` with no arguments, so the no-argument behaviour is the
contract these tests exist to pin: the CLI may add options, it may not change what happens
without them.
"""

import os
import re


import pytest

from bridge.config import load_config
import cli
import verdict_export
import deploy_pipeline
from _bridge_env import bridge_env
from _fake_sources import mk
from _fake_sources import FakeSources
from _deploy_pipeline_fakes import github
from bridge.types import Check


def _silence(ran, names=("n8n",), **env):
    """STATE the registry, the I/O and the environment, so main() runs touching nothing live.

    Returns the `checks=` / `sources=` / `env=` / `exposition=` keyword arguments to hand
    `cli.main`, which is how a test says which checks exist and what they read without mutating
    a module. `env` is the rendered pod environment, the one the pod's `main()` reads, with
    `HEARTBEAT_FILE` pointed at the null device so a cycle's heartbeat writes nowhere.

    Args:
      ran: Collects the name of every check body that ran.
      names: The registry to run — one `Check` per name, each recording into `ran`.
      **env: Overrides laid on the rendered env, as `bridge_env` takes them.
    """
    return {
        "env": bridge_env(HEARTBEAT_FILE=os.devnull, **env),
        "checks": [Check(n, mk(ran, n)) for n in names],
        "sources": FakeSources(),
        # Unserved, so a looping main() binds no port. The rendered token is blank, so the
        # family reads nothing either.
        "exposition": deploy_pipeline.Exposition(),
        "check_exposition": verdict_export.CheckExposition(300),
    }


def _gauge(wired, name):
    """The value `wired`'s exporter holds for the row `name`, or None when it holds none."""
    body = wired["check_exposition"].body().decode()
    found = re.search(r'^homelab_check_success\{check="%s"\} (\S+)$' % name, body, re.M)
    return None if found is None else float(found.group(1))


def test_no_arguments_means_loop_forever_and_export(cfg):
    """The pod's own invocation: --once is off, so it loops and exports.

    The Deployment runs `python /app/cli.py` with no arguments, so "keeps looping" is the one
    behaviour the CLI may not change. Asserting the argparse defaults alone would pass even if
    main() returned after the first cycle, so this drives main() into the sleep and stops it
    there.
    """
    args = cli.build_parser().parse_args([])
    assert args.once is False
    assert args.checks == []

    ran = []
    wired = _silence(ran)

    class _Slept(Exception):
        pass

    def _sleep(seconds):
        assert seconds == cfg.INTERVAL
        raise _Slept

    with pytest.raises(_Slept):
        cli.main([], sleep=_sleep, **wired)
    assert ran == ["n8n"]
    assert _gauge(wired, "n8n") == 1.0


def test_only_the_looping_pod_posts_the_long_mute_line():
    posted = []
    wired = _silence([], DISCORD_WEBHOOK_URL="https://discord.com/api/webhooks/1/abc")
    wired["sources"] = FakeSources(
        prom_scalar=lambda _q: 24,
        post_json=lambda url, _payload: posted.append(url),
    )

    class _Slept(Exception):
        pass

    def _sleep(seconds):
        raise _Slept

    assert cli.main(["--once"], **wired) == 0
    assert posted == []
    with pytest.raises(_Slept):
        cli.main([], sleep=_sleep, **wired)
    assert posted == ["https://discord.com/api/webhooks/1/abc?wait=true"]


def test_the_loop_publishes_the_deploy_pipeline_gauges_after_the_checks_run():
    """The family runs in the looping pod, after the cycle's checks, on the one `Sources`."""
    ran = []
    wired = _silence(ran, DEPLOY_PIPELINE_GITHUB_TOKEN="read-only-token")
    wired["sources"] = github()

    class _Slept(Exception):
        pass

    def _sleep(seconds):
        assert _gauge(wired, "n8n") == 1.0
        raise _Slept

    with pytest.raises(_Slept):
        cli.main([], sleep=_sleep, **wired)
    body = wired["exposition"].body().decode()
    assert "homelab_deploy_hold_active 0.0" in body
    assert "homelab_deploy_prod_digest_match 1.0" in body


def test_once_publishes_nothing_and_reads_no_github():
    """`--once` is the hand-run beside the pod, so it neither serves nor reads the family."""
    # fact: k8s/roles/monitor-bridge/CLAUDE.md#The two exporters
    wired = _silence([], DEPLOY_PIPELINE_GITHUB_TOKEN="read-only-token")
    assert cli.main(["--once"], **wired) == 0
    assert wired["exposition"].body() == b""
    assert wired["sources"].calls == []


def test_every_cycle_reads_the_one_state_main_built():
    """Streaks and probe caches live on `src.state`, so main() must hand every cycle ONE `Sources`.

    A `Sources` rebuilt per cycle would zero every hysteresis counter each INTERVAL, and no check
    test could see it, since each reuses one fake. `sources` is left to main() to build here, and
    `--check counter` keeps the gates from sending a live query. The
    second cycle stops the loop with a BaseException, which `_evaluate` does not catch.
    """
    wired = _silence([], INTERVAL="0")
    del wired["sources"]
    seen = []

    class _Stop(BaseException):
        pass

    def counter(_cfg, src):
        src.state.down_streaks["counter"] = src.state.down_streaks.get("counter", 0) + 1
        seen.append(src.state)
        if len(seen) == 2:
            raise _Stop
        return True, "counted"

    wired["checks"] = [Check("counter", counter)]
    with pytest.raises(_Stop):
        cli.main(["--check", "counter"], **wired)
    assert seen[0] is seen[1]
    assert seen[1].down_streaks["counter"] == 2


def test_the_registry_is_built_from_the_table_when_checks_is_none(capsys):
    """The pod's own path: `checks is None` builds the registry with `registry.build_checks`.

    Every other test here STATES `checks=`, so the branch the Deployment actually takes would
    otherwise be untested. The run is narrowed to one row of the real table, so the row's real
    body runs and the log names it.
    """
    wired = _silence([])
    argv = ["--once", "--check", "arr_queue"]
    assert cli.main(argv, env=wired["env"], checks=None, sources=wired["sources"]) == 0
    out = capsys.readouterr().out
    assert re.search(r"checks=1/\d+\)", out), out
    assert re.search(r"^(OK  |DOWN) arr_queue - ", out, re.M), out


def test_check_flag_names_one_row_without_its_gate():
    """`--check b2_storage` alone runs that row: the gate it names is not in `only`, so it
    reads as up and does not run, which is the filter the operator asked for.
    """
    # fact: k8s/roles/monitor-bridge/CLAUDE.md#A shared test helper goes under `tests/`, never beside `cli.py`; the smoke test is operator-only
    ran = []
    wired = _silence(ran, names=("b2_reachable", "b2_storage", "n8n"))
    assert cli.main(["--once", "--check", "b2_storage"], **wired) == 0
    assert ran == ["b2_storage"]


def test_an_unknown_check_name_exits_two_without_running_anything(capsys):
    ran = []
    wired = _silence(ran)
    assert cli.main(["--once", "--check", "no_such_check"], **wired) == 2
    assert ran == []
    assert "unknown check name: no_such_check" in capsys.readouterr().err


def test_a_rendered_key_missing_from_the_env_is_recorded_rather_than_defaulted():
    """A key the pod environment renders has no Python default, so its absence is a
    config fault main() reports, never a quiet fall back to a second copy of the value."""
    # fact: k8s/roles/monitor-bridge/CLAUDE.md#Configuration is a parameter, not a module global
    env = bridge_env()
    del env["ARR_TITLE_HOLD_GRACE_H"]
    cfg = load_config(env)
    assert cfg.ARR_TITLE_HOLD_GRACE_H == 0
    assert [
        p for p in cfg.CONFIG_PROBLEMS if p.startswith("ARR_TITLE_HOLD_GRACE_H ")
    ] == [
        "ARR_TITLE_HOLD_GRACE_H is unset; templates/config/env.yaml.j2 renders it, so this env "
        "is not the one the pod gets"
    ]


def test_main_reports_config_problems_and_exits_two(capsys):
    # fact: k8s/roles/monitor-bridge/CLAUDE.md#Configuration is a parameter, not a module global
    ran = []
    wired = _silence(ran, ARR_TITLE_HOLD_GRACE_H="ninety")
    assert cli.main(["--once"], **wired) == 2
    assert ran == []
    assert "ARR_TITLE_HOLD_GRACE_H" in capsys.readouterr().err
