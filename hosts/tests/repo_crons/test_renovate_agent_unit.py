#!/usr/bin/env python3
"""The renovate-agent systemd unit and prompt must keep the guards that bound an unattended run.

The unit spends a Claude session that picks PRs for the lander to land. Its caps come from
`templates/renovate-agent-pins.j2`, never from the inventory, and the prompt quotes the same pins
the unit and config carry.

Run: uv run pytest hosts/tests/repo_crons/test_renovate_agent_unit.py
"""

import json
import re

import land_renovate_pr
import pytest
import renovate_agent
import renovate_identity
from deploy_tools import promotion_window
from deploy_tools.promote_lib import reboot_window
from lib import yaml_fast
from _helpers import REPO, K8S_ROLES
from _setup_render import COMPONENTS, render_component_text, role_context
from _unit_text import directive
from lib.guard_jinja_env import template_env
from lib.json_types import as_object

NAME = "renovate-agent"
COMPONENT = COMPONENTS / NAME
UNIT = "homelab-renovate-agent.service.j2"
PROMPT = "prompt.txt.j2"
SPEC: dict = as_object(
    yaml_fast.safe_load((COMPONENT / "component.yml").read_text()),
    "renovate-agent component.yml",
)
DEFAULTS = COMPONENT / "defaults" / "main.yml"
RENOVATE = REPO / "renovate.json"


def render(template: str, overrides: dict | None = None) -> str:
    """One of this component's templates rendered at inventory values, `overrides` on top."""
    return render_component_text(NAME, template, overrides)


@pytest.fixture(scope="module")
def unit() -> str:
    """The unit rendered at inventory values."""
    return render(UNIT)


@pytest.fixture(scope="module")
def defaults() -> dict:
    return as_object(yaml_fast.safe_load(DEFAULTS.read_text()), "defaults/main.yml")


def test_the_lander_pins_land_sh_to_renovates_prs() -> None:
    """The contract's "never a PR by another author" is held twice: by the lander's own
    check, and by `land.sh --arm-merge`, which reads LAND_REQUIRE_AUTHOR from the lander's
    unit. The login must be gh's spelling of Renovate, the one `renovate_identity` owns and the
    wrapper's census and the lander's check both read."""
    # fact: hosts/components/renovate-agent/CLAUDE.md#Autonomous-role contract (it merges and deploys with no human in the loop)
    envs = directive(render("renovate-agent-land@.service.j2"), "Environment")
    required = [e for e in envs if e.startswith("LAND_REQUIRE_AUTHOR=")]
    assert required, "the unit sets no LAND_REQUIRE_AUTHOR"
    pinned = required[-1].removeprefix("LAND_REQUIRE_AUTHOR=")
    assert pinned == renovate_identity.GH_AUTHOR
    lookalike = "renovate-fan"
    for login, admitted in ((pinned, True), (lookalike, False)):
        pr = {"number": 1, "author": {"login": login}, "headRefName": "renovate/x"}
        reasons = land_renovate_pr.refusals(pr, frozenset())
        assert any("author" in r for r in reasons) is not admitted, login
    bot = renovate_identity.BOT_LOGIN
    listing = json.dumps(
        [
            [
                {"number": 1, "user": {"login": bot}, "head": {"ref": "renovate/a"}},
                {
                    "number": 2,
                    "user": {"login": lookalike},
                    "head": {"ref": "renovate/b"},
                },
            ]
        ]
    )
    assert [pr.number for pr in renovate_agent._renovate_prs(listing)] == [1]


def test_onfailure_pages(unit: str) -> None:
    assert "homelab-alert@%n.service" in directive(unit, "OnFailure")


def test_unit_timeout_sits_above_the_wrapper_timeout(defaults: dict) -> None:
    """The wrapper's own kill must trip first — it posts a digest, where systemd's kill does not.

    systemd's ceiling kills the whole cgroup, which can take a `land.sh` down mid-Ansible-run.
    """
    unit_timeout = defaults["renovate_agent_unit_timeout"]
    assert unit_timeout.endswith("min"), f"expected minutes, got {unit_timeout}"
    unit_s = int(unit_timeout[:-3]) * 60
    assert unit_s > int(defaults["renovate_agent_run_timeout_s"]) + 300, (
        "TimeoutStartSec must exceed RUN_TIMEOUT_S with room for the two gh censuses"
    )


def test_arming_is_wired_in_both_directions() -> None:
    """A switch that only turns on is a one-way door."""
    link = SPEC["enable"]["homelab-renovate-agent.timer"]
    assert link == {"target": "timers.target", "when": "renovate_agent_enabled"}


def test_the_disarmed_marker_follows_the_arm_flag_both_ways() -> None:
    """RenovateAgentLandsNothing goes quiet on the marker, so the marker must track the flag.

    Disarming ships the series the rule's `unless` reads; arming drops the file from the package.
    """
    rules = K8S_ROLES / "observability/files/rules/host-checks.yaml"
    rule_file: dict = as_object(yaml_fast.safe_load(rules.read_text()), rules.name)
    [group] = rule_file["groups"]
    [rule] = [r for r in group["rules"] if r["alert"] == "RenovateAgentLandsNothing"]
    [(metric, check)] = re.findall(
        r'unless on \(origin\) \((\w+)\{check="([^"]+)",origin="daniel-box"\} == 1\)',
        rule["expr"],
    )
    [entry] = [
        f
        for f in SPEC["files"]
        if f["dst"].startswith("/var/lib/node-exporter-textfile/")
    ]
    assert entry["dst"].endswith("/renovate-agent-disarmed.prom")
    assert entry["when"] == "not renovate_agent_enabled"
    content = (COMPONENT / entry["src"]).read_text()
    assert re.search(rf'^{metric}\{{check="{check}"\}} 1$', content, re.M)


def test_reconcile_never_restarts_a_session() -> None:
    """A package install must not kill a landing or spend a session as a side effect."""
    for name in ("homelab-renovate-agent", "homelab-renovate-agent-session"):
        assert SPEC["units"][f"{name}.service"] == {"policy": "manual"}
    activates = [
        f
        for f in SPEC["files"]
        if f.get("activate", "").partition(":")[2]
        in ("homelab-renovate-agent.service", "homelab-renovate-agent.timer")
    ]
    assert activates == []


CONFIG = "config.env.j2"
SESSION_CONF = "session.conf.j2"
SESSION_UNIT = "homelab-renovate-agent-session.service.j2"
PINNED = (
    "max_prs",
    "model",
    "permission_mode",
    "budget_usd",
    "run_timeout_s",
    "unit_timeout",
    "session_timeout_s",
)


def pins() -> dict:
    """What renovate-agent-pins.j2 exports to the templates that import it, by name."""
    env = template_env(COMPONENT / "templates")
    module = env.get_template("renovate-agent-pins.j2").make_module(
        role_context(COMPONENT)
    )
    return {name: getattr(module, name) for name in PINNED}


def test_the_pins_equal_the_defaults(defaults: dict) -> None:
    """The docs fragments read the defaults, so a changed pin has to change its default too."""
    for name, value in pins().items():
        assert defaults[f"renovate_agent_{name}"] == value, name


def test_the_config_unit_and_prompt_quote_the_pins(unit: str) -> None:
    pinned = pins()
    for template, keys in (
        (CONFIG, ("run_timeout_s", "session_timeout_s", "max_prs")),
        (SESSION_CONF, ("model", "permission_mode", "budget_usd")),
    ):
        config = render(template)
        for name in keys:
            assert f"{name.upper()}={pinned[name]}\n" in config, (template, name)
    assert directive(unit, "TimeoutStartSec") == [pinned["unit_timeout"]]
    # systemd stops the session at its wall clock, and the runner reads Result=timeout.
    session = render(SESSION_UNIT, {"renovate_agent_user": "session-sentinel"})
    assert directive(session, "TimeoutStartSec") == [str(pinned["session_timeout_s"])]
    assert directive(session, "User") == ["renovate-agent"]
    assert directive(session, "ExecStart")[0].endswith("/renovate_session.py")
    assert str(pinned["max_prs"]) in render(PROMPT)


SESSION_RULE = "50-renovate-agent-session.rules.j2"
LAND_RULE = "50-renovate-agent-land.rules.j2"


@pytest.mark.parametrize("template", [SESSION_RULE, LAND_RULE])
def test_only_the_controller_may_start_the_units(template: str) -> None:
    """The session user starts nothing, whatever the inventory says."""
    rule = render(template, {"renovate_agent_user": "session-sentinel"})
    assert 'subject.user !== "renovate-agent-ctl"' in rule
    assert '"renovate-agent"' not in rule


def test_the_session_rule_admits_only_starting_the_session_unit() -> None:
    rule = render(SESSION_RULE)
    assert 'action.lookup("unit") !== "homelab-renovate-agent-session.service"' in rule
    assert 'action.lookup("verb") !== "start"' in rule
    assert rule.count("polkit.Result.YES") == 1


@pytest.mark.parametrize(
    "template",
    [CONFIG, UNIT, PROMPT, SESSION_UNIT, SESSION_CONF, "renovate-agent-setup.sh.j2"],
)
def test_an_inventory_value_moves_no_cap(template: str) -> None:
    """A PR that edits only host_vars must not raise a cap or widen the permission mode."""
    # fact: hosts/components/renovate-agent/CLAUDE.md#Autonomous-role contract (it merges and deploys with no human in the loop)
    moved = {
        "renovate_agent_max_prs": 97,
        "renovate_agent_model": "moved-model",
        "renovate_agent_permission_mode": "bypassPermissions",
        "renovate_agent_budget_usd": 9731,
        "renovate_agent_run_timeout_s": 973100,
        "renovate_agent_unit_timeout": "9731min",
        "renovate_agent_session_timeout_s": 97310,
        "renovate_agent_user": "moved-user",
        "renovate_agent_ctl_home": "/srv/moved-ctl",
    }
    assert render(template, moved) == render(template)


def test_the_daily_run_starts_after_renovates_window_and_the_reboots() -> None:
    """An earlier start misses PRs still in CI, and on Sunday its landings cannot promote."""
    # fact: hosts/components/renovate-agent/CLAUDE.md#Autonomous-role contract (it merges and deploys with no human in the loop)
    found = re.fullmatch(
        r"\*-\*-\* (\d\d):(\d\d):00 UTC", SPEC["checks"][NAME]["on_calendar"]
    )
    assert found, "both windows are in UTC, so the run is too"
    start = int(found[1]) * 60 + int(found[2])
    renovate: dict = as_object(json.loads(RENOVATE.read_text()), "renovate.json")
    [closes] = re.findall(r"^before (\d+)am$", "\n".join(renovate["schedule"]), re.M)
    assert "timezone" not in renovate
    assert start > int(closes) * 60
    minute, hour, *_ = promotion_window.end_cron(
        reboot_window.read_schedule(REPO)
    ).split()
    assert start >= int(hour) * 60 + int(minute)


def test_the_session_and_the_controller_meet_in_one_exchange_directory() -> None:
    """The session writes where the prompt says, and the runner reads where its config says."""
    [(prompt_dir,)] = [
        m.groups() for m in [re.search(r"`(/\S+)/requests/`", render(PROMPT))] if m
    ]
    setup = render("renovate-agent-setup.sh.j2")
    for template in (CONFIG, SESSION_CONF):
        assert f"\nEXCHANGE_DIR={prompt_dir}\n" in render(template), template
    assert re.search(
        rf'^install -d -o "\$ctl" -g "\$agent" -m 2750 {re.escape(prompt_dir)}$',
        setup,
        re.MULTILINE,
    ), "the setup must create the exchange the runner and the session use"
