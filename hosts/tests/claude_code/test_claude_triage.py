#!/usr/bin/env python3
"""Unattended triage runs capped, as its own controller and session users, and only the controller
may start it.

The claude-code host component ships claude-triage@.service, its polkit rule and its two pages
from `hosts/components/claude-code/templates/`. Each test pins one leg of the design in docs/claude/sessions/claude-agent-user.md,
"Alert-triggered triage". The runner's own behaviour is tested beside it, in
hosts/components/claude-code/tests/test_claude_triage_run.py.

Run: uv run pytest hosts/tests/claude_code/test_claude_triage.py
"""

import ast
import json
import re
from types import SimpleNamespace

import pytest
from _helpers import REPO, K8S_ROLES, load_defaults
from _k8s_render import render_role_template
from _setup_render import CLAUDE_CODE, render_component_text, role_context
from _unit_text import directive
from lib.guard_jinja_env import template_env
from lib.json_types import as_object
from lib import yaml_fast

ROLE = CLAUDE_CODE
UNIT = "claude-triage@.service.j2"
SESSION_UNIT = "claude-triage-session.service.j2"
RULE = "50-claude-triage.rules.j2"
RUNNER = ROLE / "files" / "claude_triage_run.py"
CONFIG = "claude-triage-config.env.j2"


def runner_constants() -> dict:
    """EPISODE_ID's pattern, STATES and the two wait margins, read from the runner's source.

    Read rather than imported: a role's `files/` is on no test's path but its own `tests/`.
    """
    found = {}
    for node in ast.parse(RUNNER.read_text()).body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name in ("STATES", "SESSION_WAIT_MARGIN_S", "RESTART_WAIT_MARGIN_S"):
                found[name] = ast.literal_eval(node.value)
            elif name == "EPISODE_ID" and isinstance(node.value, ast.Call):
                found[name] = ast.literal_eval(node.value.args[0])
    assert set(found) == {
        "STATES",
        "EPISODE_ID",
        "SESSION_WAIT_MARGIN_S",
        "RESTART_WAIT_MARGIN_S",
    }, "the runner moved its constants"
    return found


def defaults() -> dict:
    return load_defaults(ROLE)


def unit(overrides: dict | None = None) -> str:
    return render_component_text("claude-code", UNIT, overrides)


def pins() -> SimpleNamespace:
    """What claude-triage-pins.j2 exports to the templates that import it."""
    env = template_env(ROLE / "templates")
    module = env.get_template("claude-triage-pins.j2").make_module(role_context(ROLE))
    return SimpleNamespace(**vars(module))


# An alert triage raises itself, one a route would open for every host check, and the Pi's, which
# neither the session nor the restart broker reaches.
NEVER_DIAGNOSED = (
    "SystemdUnitsFailed",
    "ClaudeTriageNotDiagnosing",
    "CheckFailed",
    "CheckNotReporting",
    "ScrapeTargetDown:daniel-pi0",
    "ScrapeTargetFlapping:daniel-pi0",
    "HostCheckOverdue:daniel-pi0",
)
BUDGET_CEILING_USD = 5
RUNS_A_DAY_CEILING = 10


def test_the_pins_route_no_alert_triage_must_not_open_and_bound_its_spend() -> None:
    pinned = pins()
    assert {
        key: pinned.poll_routes.get(key) for key in NEVER_DIAGNOSED
    } == dict.fromkeys(NEVER_DIAGNOSED, "none")
    assert "triage" in pinned.poll_routes.values()
    assert 0 < pinned.budget_usd <= BUDGET_CEILING_USD
    assert 0 < pinned.daily_cap <= RUNS_A_DAY_CEILING


# The package renderer puts inventory above a component's defaults, so only a template's own pin
# holds here.
RAISED = {
    "claude_code_triage_agent_user": "triage-sentinel-user",
    "claude_code_agent_user": "agent-sentinel-user",
    "claude_code_triage_state_dir": "/srv/triage-sentinel",
    "claude_code_triage_budget_usd": 999,
    "claude_code_triage_max_turns": 999,
    "claude_code_triage_run_timeout_s": 99999,
    "claude_code_triage_daily_cap": 99,
    "claude_code_triage_poll_mode": "armed",
    "claude_code_triage_poll_routes": {"HostLogErrors": "triage"},
}


@pytest.mark.parametrize(
    "template",
    [
        UNIT,
        RULE,
        CONFIG,
        SESSION_UNIT,
        "claude-triage-poll.service.j2",
        "claude-triage-tmpfiles.conf.j2",
    ],
)
def test_an_inventory_value_under_the_role_names_moves_nothing(template) -> None:
    assert render_component_text(
        "claude-code", template, RAISED
    ) == render_component_text("claude-code", template)


def config_env(overrides: dict | None = None) -> dict[str, str]:
    return dict(
        line.split("=", 1)
        for line in render_component_text("claude-code", CONFIG, overrides).splitlines()
        if "=" in line and not line.startswith("#")
    )


def test_the_config_carries_the_pins() -> None:
    """The red half of the test above: the config does read the pins file."""
    pinned = pins()
    config = config_env()
    assert config["BUDGET_USD"] == str(pinned.budget_usd)
    assert config["DAILY_CAP"] == str(pinned.daily_cap)
    assert config["POLL_MODE"] == pinned.poll_mode
    assert json.loads(config["POLL_ROUTES"]) == pinned.poll_routes
    assert config["STATE_DIR"] == pinned.state_dir


def test_the_run_outlasts_the_session_and_the_restart_it_waits_for() -> None:
    # fact: docs/claude/sessions/claude-code-host-units.md#Autonomous-role contract (`claude-triage@`, a session started by a monitor episode)
    config = config_env({"claude_code_restart_enabled": True})
    broker = json.loads(
        render_component_text("claude-code", "claude-restart-config.json.j2")
    )
    broker_unit = render_component_text("claude-code", "claude-restart@.service.j2")
    session = render_component_text("claude-code", SESSION_UNIT)
    assert json.loads(config["RESTART_NAMES"]) == sorted(broker["allowlist"])
    assert config["RESTART_VERDICT"] == f"{broker['state_dir']}/verdict"
    assert directive(broker_unit, "TimeoutStartSec") == [config["RESTART_TIMEOUT_S"]]
    margins = runner_constants()
    waits = int(directive(session, "TimeoutStartSec")[0])
    waits += margins["SESSION_WAIT_MARGIN_S"]
    waits += int(config["RESTART_TIMEOUT_S"]) + margins["RESTART_WAIT_MARGIN_S"]
    assert int(directive(unit(), "TimeoutStartSec")[0]) > waits


# The pinned users (claude-triage-pins.j2): the controller and the session.
CTL_USER = "claude-triage-ctl"
SESSION_USER = "claude-triage"


def test_the_unit_runs_as_the_agent_with_its_own_credential_and_a_clean_stop() -> None:
    text = unit()
    assert directive(text, "User") == [CTL_USER]
    # The controller reads the session's result through the session user's group.
    assert directive(text, "SupplementaryGroups") == [SESSION_USER]
    # The session unit holds the credential; the runner never needs it.
    assert directive(text, "LoadCredential") == []
    session = render_component_text("claude-code", SESSION_UNIT)
    assert directive(session, "User") == [SESSION_USER]
    assert directive(session, "LoadCredential") == [
        "claude_oauth_token:/etc/claude-triage/oauth-token"
    ]
    assert directive(session, "KillSignal") == ["SIGINT"]
    # The session's own wall clock trips before the runner's, so the runner still records it.
    assert int(directive(session, "TimeoutStartSec")[0]) < int(
        directive(text, "TimeoutStartSec")[0]
    )
    assert directive(session, "ExecStart")[0].endswith(
        "/opt/claude-triage/claude_triage_session.py"
    )
    assert directive(text, "OnFailure") == ["homelab-alert@%n.service"]
    # A busy lock is a wait, not a failure.
    assert directive(text, "SuccessExitStatus") == ["75"]
    (start,) = directive(text, "ExecStart")
    assert start.startswith("/usr/bin/flock -n -E 75 ")
    assert start.endswith("/opt/claude-triage/claude_triage_run.py %i")
    poll = render_component_text("claude-code", "claude-triage-poll.service.j2")
    assert directive(poll, "User") == [CTL_USER]
    assert directive(poll, "OnFailure") == ["homelab-claude-triage-poll-alert.service"]
    (start,) = directive(poll, "ExecStart")
    assert start.endswith("/opt/claude-triage/claude_triage_poll.py")


def rule_patterns(rendered: str) -> list[re.Pattern]:
    found = re.findall(r"!/(\^[^/]+\$)/\.test\(unit\)", rendered)
    assert len(found) == 2, "the rule no longer tests both unit shapes"
    return [re.compile(p) for p in found]


def admitted(name: str) -> bool:
    rendered = render_component_text("claude-code", RULE)
    exact = re.findall(r'unit !== "([^"]+)"', rendered)
    return name in exact or any(p.search(name) for p in rule_patterns(rendered))


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("claude-triage@20261015t1830-memory.service", True),
        ("claude-triage@drill.service", True),
        ("claude-triage-report-alert@drill:diagnosed.service", True),
        ("claude-triage-report-alert@drill:failed.service", True),
        ("claude-triage-report-alert@drill:capped.service", True),
        ("homelab-claude-triage-session.service", True),
        ("homelab-claude-triage-session@drill.service", False),
        ("claude-triage@Drill.service", False),
        ("claude-triage@-drill.service", False),
        ("claude-triage@drill.service.d", False),
        ("claude-triage-report-alert@drill:merged.service", False),
        ("claude-triage-report-alert@drill.service", False),
        ("homelab-claude-land@3633.service", False),
        ("claude-triage-alert.service", False),
    ],
)
def test_the_rule_admits_only_a_run_and_its_page_in_the_runners_shapes(
    name, expected
) -> None:
    assert admitted(name) is expected


def test_the_rule_and_the_runner_agree_on_the_episode_id_and_states() -> None:
    rendered = render_component_text("claude-code", RULE)
    constants = runner_constants()
    assert constants["EPISODE_ID"].strip("^$") in rendered
    assert f":({'|'.join(constants['STATES'])})\\.service$" in rendered
    assert f'subject.user !== "{CTL_USER}"' in rendered
    # Neither the agent, whose interactive sessions read untrusted text, nor the session user.
    assert f'"{defaults()["claude_code_agent_user"]}"' not in rendered
    assert f'"{SESSION_USER}"' not in rendered
    assert 'action.lookup("verb") !== "start"' in rendered
    assert rendered.count("polkit.Result.YES") == 1


def test_the_artifacts_pod_mounts_the_report_tree_the_host_creates() -> None:
    """The host plane creates the tree and the Flux plane mounts it; one path, two owners."""
    # fact: k8s/roles/artifacts/CLAUDE.md#Where the pod runs, what it serves and which host directories it mounts
    report_dir, ctl_home = pins().report_dir, pins().ctl_home
    agent_home = defaults()["claude_code_agent_user_home"]
    hosts = {
        "daniel-box": {"claude_code_triage_enabled": True},
    }
    text = render_role_template("artifacts", "deployment.yaml", {"hosts": hosts})
    deployment: dict = as_object(yaml_fast.safe_load(text), "artifacts deployment.yaml")
    paths = {
        v["hostPath"]["path"]
        for v in deployment["spec"]["template"]["spec"]["volumes"]
        if "hostPath" in v
    }
    assert report_dir in paths
    tmpfiles = render_component_text("claude-code", "claude-triage-tmpfiles.conf.j2")
    assert re.search(rf"^d {re.escape(report_dir)} 2750 ", tmpfiles, re.M)
    assert report_dir.startswith(ctl_home + "/")
    assert not ctl_home.startswith(agent_home + "/")


def test_the_alert_names_and_labels_the_poller_matches_on_exist() -> None:
    """A renamed hold alert or mute label would make the poller's gate match nothing."""
    poller = (ROLE / "files" / "claude_triage_poll.py").read_text()
    assert 'HOLD_ALERT = "DeployHoldActive"' in poller
    observability = K8S_ROLES / "observability"
    rules = (observability / "files" / "rules" / "deploy-pipeline.yaml").read_text()
    assert "- alert: DeployHoldActive\n" in rules
    secret: dict = as_object(
        yaml_fast.safe_load(
            render_role_template("observability", "alertmanager-secret.yaml")
        ),
        "alertmanager-secret.yaml",
    )
    alertmanager: dict = as_object(
        yaml_fast.safe_load(secret["stringData"]["alertmanager.yml"]),
        "alertmanager.yml",
    )
    routes = alertmanager["route"]
    matchers = {m for r in routes["routes"] for m in r.get("matchers", [])}
    for label in ("shadow", "drill"):
        assert f'{label}!="true"' in poller
        assert f'{label}="true"' in matchers


def test_the_pollers_fallback_address_is_the_pinned_prometheus_cluster_ip() -> None:
    """Prometheus publishes loopback only on its own node; the ClusterIP reaches it anywhere."""
    observability = load_defaults(K8S_ROLES / "observability")
    ip = observability["observability_prometheus_cluster_ip"]
    assert defaults()["claude_code_triage_prom_urls"] == [
        "http://127.0.0.1:9090",
        f"http://{ip}:9090",
    ]
    assert config_env()["PROM_URLS"] == f"http://127.0.0.1:9090 http://{ip}:9090"


def test_the_poller_mutes_for_the_whole_weekly_reboot_window() -> None:
    """Five minutes of lead, then the five-minute shutdown delay and 40 of recovery."""
    config = config_env()
    assert (config["REBOOT_BEFORE_MIN"], config["REBOOT_GRACE_MIN"]) == ("5", "45")


def test_the_sessions_overlay_is_renovates_with_the_hooks_moved_to_the_controllers_tools() -> (
    None
):
    """One server floor for both unattended sessions; only where the hook scripts live differs."""
    renovate = json.loads(
        (
            REPO / "hosts/components/renovate-agent/files/claude-settings-overlay.json"
        ).read_text()
    )
    triage = json.loads(
        (ROLE / "files" / "claude-triage-settings-overlay.json").read_text()
    )
    assert triage["permissions"] == renovate["permissions"]
    moved = json.loads(
        json.dumps(renovate["hooks"]).replace(
            '"/var/lib/renovate-agent-tools/', '"/var/lib/claude-triage-tools/'
        )
    )
    assert triage["hooks"] == moved


@pytest.mark.parametrize("template", [UNIT, "claude-triage-poll.service.j2"])
def test_what_the_triage_units_write_is_kept_from_the_operators_group(template) -> None:
    """The operator traverses the state dir, so a file there is reachable by its fixed name."""
    text = render_component_text("claude-code", template)
    assert directive(text, "UMask") == ["0027"]


def tmpfiles() -> dict[str, tuple[str, str, str]]:
    """Each directory the tmpfiles file declares: path -> (mode, owner, group)."""
    text = render_component_text(
        "claude-code",
        "claude-triage-tmpfiles.conf.j2",
        {"sys_user": "ubuntu", "claude_code_agent_operator_read": True},
    )
    return {
        fields[1]: (fields[2], fields[3], fields[4])
        for fields in (line.split() for line in text.splitlines())
        if fields and fields[0] == "d"
    }


def test_no_triage_path_sits_where_the_agent_or_the_session_could_rename_it() -> None:
    """A path inside a home its user owns can be renamed and replaced by that user (I1)."""
    pinned = pins()
    homes = (defaults()["claude_code_agent_user_home"], pinned.session_home)
    for path in (
        pinned.state_dir,
        pinned.exchange_dir,
        pinned.tools_dir,
        pinned.clone_dir,
        pinned.report_dir,
    ):
        assert not any(path.startswith(home + "/") for home in homes), path


def test_the_session_shares_only_read_access_with_the_controller() -> None:
    """The session reads the clone, the toolchain and the exchange through its group; tmpfiles
    gives it no write on any of them. The runner recreates the exchange's out/ for each run, and
    the session's home is only the mountpoint of its per-run tmpfs."""
    # fact: docs/claude/sessions/claude-code-host-units.md#Autonomous-role contract (`claude-triage@`, a session started by a monitor episode)
    declared = tmpfiles()
    module = pins()
    expected = {
        "exchange_dir": ("2750", CTL_USER, SESSION_USER),
        "tools_dir": ("2750", CTL_USER, SESSION_USER),
        "clone_dir": ("2750", CTL_USER, SESSION_USER),
        "session_home": ("0755", "root", "root"),
    }
    for name, entry in expected.items():
        assert declared[getattr(module, name)] == entry, name
    # 0710 lets `probe.py applied` stat the inbox without listing the records.
    assert declared[module.state_dir] == ("0710", CTL_USER, "ubuntu")
    # Made under a 0022 umask these are 0755; tmpfiles resets them.
    for name in ("runs", "done"):
        assert declared[f"{module.state_dir}/{name}"] == ("0750", CTL_USER, CTL_USER)
