#!/usr/bin/env python3
"""The agent user lands its own PRs only through homelab-claude-land@<n>.service.

land.sh's landing policy decides what lands.

`roles/setup/claude_code` holds the unit, the polkit rule that lets `claude` start it, and the
approval list land.sh reads, and the claude-code host component ships them. Each test pins one
leg. A leg that slips fails no deploy: the unit still lands PRs, only with more reach than the
design gives the agent.

Run: uv run pytest hosts/tests/claude_code/test_claude_lander.py
"""

import re
import shlex
from pathlib import Path

import pytest
from _helpers import REPO
from _setup_render import CLAUDE_CODE, render_component_text, role_context
from _unit_text import directive
from deploy_tools.land_lib import handoff, options, policy
from dev.fanout_lib.account import running_account
from dev.fanout_lib.target import branch_name
from lib.worktree_owner import WORKTREE_PREFIX_ENV
from lib import yaml_fast
from lib.guard_jinja_env import template_env
from lib.exit_codes import LAND_NEEDS_APPROVAL
from lib.json_types import as_object, as_object_list

ROLE = CLAUDE_CODE
UNIT = "claude-land@.service.j2"
RULE = "50-claude-land.rules.j2"
PATHS = "claude-land-approval-paths.j2"
PINS = "claude-land-pins.j2"
COMPONENT = ROLE / "component.yml"
OPERATOR = "lander-sentinel-operator"


def defaults(directory: Path = ROLE) -> dict:
    return as_object(
        yaml_fast.safe_load((directory / "defaults" / "main.yml").read_text()),
        "defaults/main.yml",
    )


def pins() -> dict[str, str]:
    """What claude-land-pins.j2 exports to the templates that import it, by name."""
    env = template_env(ROLE / "templates")
    module = env.get_template(PINS).make_module(role_context(ROLE))
    names = ("unit", "checkout", "branch_prefix", "author", "agent_user", "approver")
    return {name: getattr(module, name) for name in names}


def unit(overrides: dict | None = None) -> str:
    return render_component_text("claude-code", UNIT, overrides)


def environment(text: str) -> dict[str, str]:
    return dict(e.split("=", 1) for e in directive(text, "Environment"))


def test_the_unit_runs_land_sh_as_the_operator_from_the_primary_checkout() -> None:
    rendered = unit({"sys_user": OPERATOR})
    assert directive(rendered, "User") == [OPERATOR]
    checkout = f"/home/{OPERATOR}/server"
    assert directive(rendered, "WorkingDirectory") == [checkout]
    (exec_start,) = directive(rendered, "ExecStart")
    argv = shlex.split(exec_start)
    land = f"{checkout}/scripts/deploy_tools/land.sh"
    assert land in argv and (REPO / "scripts/deploy_tools/land.sh").is_file()


def test_every_failure_but_a_refusal_for_want_of_approval_fails_the_unit_and_pages() -> (
    None
):
    """land.sh exits 1 for every other refusal, so accepting 1 would hide a real failure.

    Nothing re-runs the unit, and the session that asked may be gone.
    """
    assert directive(unit(), "SuccessExitStatus") == [str(LAND_NEEDS_APPROVAL)]
    assert directive(unit(), "OnFailure") == ["homelab-alert@%n.service"]


def test_land_sh_accepts_the_units_arguments_and_writes_the_verdict_where_the_session_reads() -> (
    None
):
    (exec_start,) = directive(unit(), "ExecStart")
    argv = shlex.split(exec_start)
    args = argv[argv.index(next(a for a in argv if a.endswith("/land.sh"))) + 1 :]
    opts = options.parse_args(args, "")
    assert (opts.pr, opts.arm_merge, opts.await_merge) == ("%i", True, True)
    assert not opts.detach and not opts.tags
    state_dir = directive(unit(), "StateDirectory")[0]
    assert opts.verdict_file == f"/var/lib/{state_dir}/%i.verdict"


def test_the_unit_switches_on_every_leg_of_the_landing_policy() -> None:
    env = environment(unit())
    assert (
        env[options.REQUIRE_AUTHOR_ENV] == defaults()["claude_code_agent_github_login"]
    )
    assert env[options.REQUIRE_BRANCH_PREFIX_ENV] == "worktree-claude+"
    component: dict = as_object(
        yaml_fast.safe_load(COMPONENT.read_text()), "component.yml"
    )
    files: list[dict] = as_object_list(component["files"], "files")
    (write,) = [
        entry["dst"] for entry in files if entry.get("src") == f"templates/{PATHS}"
    ]
    assert env[options.APPROVAL_PATHS_ENV] == write


def test_only_the_operators_approval_lifts_the_approval_path_refusal() -> None:
    """An approver equal to the agent's own login would let the agent approve itself."""
    approver = environment(unit())[options.APPROVER_ENV]
    assert approver == pins()["approver"]
    assert approver != defaults()["claude_code_agent_github_login"]
    owner = defaults()["claude_code_agent_user_repo"].split("/")[0]
    assert approver == owner, "the operator is the repo's owner"


def test_the_branch_prefix_is_the_one_the_fence_lets_the_agent_push() -> None:
    prefix = environment(unit())[options.REQUIRE_BRANCH_PREFIX_ENV]
    fence = defaults(REPO / "hosts" / "components" / "github-checks")[
        "github_fence_ruleset_exclude"
    ]
    # Master is excluded so the agent's account can merge a PR; the lander still lands only the
    # agent's own branches.
    assert fence == ["refs/heads/master", f"refs/heads/{prefix}**"]
    profile = {WORKTREE_PREFIX_ENV: defaults()["claude_code_agent_worktree_prefix"]}
    assert branch_name("batch", running_account(profile)).startswith(prefix)


def rule_pattern(rendered: str) -> re.Pattern:
    found = re.search(r"if \(!/(.+?)/\.test\(action\.lookup\(\"unit\"\)\)\)", rendered)
    assert found, "the rule no longer tests the unit name"
    return re.compile(found.group(1))


@pytest.mark.parametrize(
    ("name", "admitted"),
    [
        ("homelab-claude-land@3633.service", True),
        ("homelab-claude-land@1.service", True),
        ("homelab-claude-land@0.service", False),
        ("homelab-claude-land@12345678.service", False),
        ("homelab-claude-land@36a.service", False),
        ("homelab-claude-land@.service", False),
        ("homelab-claude-land@3633.service.d", False),
        ("renovate-agent-land@3633.service", False),
        ("gitops-deploy.service", False),
    ],
)
def test_the_rule_admits_only_a_landing_unit_for_a_plain_pr_number(
    name, admitted
) -> None:
    assert (
        bool(rule_pattern(render_component_text("claude-code", RULE)).search(name))
        is admitted
    )


SESSION_ACCOUNTS = '["lander-sentinel-operator", "claude"].indexOf(subject.user) < 0'


@pytest.mark.parametrize(
    ("template", "refused_user"),
    [
        (RULE, 'subject.user !== "claude"'),
        ("50-claude-fanout-alert.rules.j2", SESSION_ACCOUNTS),
        ("50-claude-stop-alert.rules.j2", SESSION_ACCOUNTS),
    ],
    ids=["land", "fanout-alert", "stop-alert"],
)
def test_a_polkit_rule_admits_only_its_users_and_the_start_verb(
    template: str, refused_user: str
) -> None:
    rendered = render_component_text(
        "claude-code",
        template,
        {"sys_user": OPERATOR, "claude_code_agents_present": ["claude"]},
    )
    assert f"if ({refused_user}) {{" in rendered
    assert 'if (action.lookup("verb") !== "start") {' in rendered
    assert rendered.count("polkit.Result.YES") == 1


AGENT_PROFILE_OVERRIDES = {
    "claude_code_agent_user": "lander-sentinel-agent",
    "claude_code_agent_github_login": "lander-sentinel-login",
    "claude_code_agent_worktree_prefix": "lander-sentinel-prefix",
}


def test_the_inventory_cannot_repoint_who_the_lander_serves() -> None:
    """Nor replace the approval list, which is literal in its template."""
    moved = {**AGENT_PROFILE_OVERRIDES, "claude_code_lander_approval_paths": ["docs/"]}
    for template in (UNIT, RULE, PATHS):
        assert render_component_text(
            "claude-code", template, moved
        ) == render_component_text("claude-code", template), template


def floor_prefixes(tmp_path) -> list[str]:
    listed = tmp_path / "approval-paths"
    listed.write_text(render_component_text("claude-code", PATHS))
    return policy.read_approval_paths(str(listed))


# What the claude-code component ships for the lander, triage, the restart broker, rootq, the
# dotfiles mirror and the config render: each grants an agent or a session something.
GRANT_SUBJECT = re.compile(
    r"claude-land|triage|claude-restart|rootq|dotfiles-(mirror|allowed-signers)|config-render"
)
# Which of those may change without the operator, and why.
SHIPPED_OFF_THE_FLOOR = {
    "units/homelab-claude-triage-poll-alert.service": "a page with no input a run sets",
    "templates/claude-dotfiles-mirror.json.j2": "the repo, paths and deadline; the script "
    "that checks each tag's signature, and the signer's key, are on the list",
    "units/homelab-claude-dotfiles-mirror.service.j2": "it only starts that script",
}


def shipped_sources(component: str) -> set[str]:
    """Every source file the component's component.yml ships or renders."""
    directory = REPO / "hosts/components" / component
    spec: dict = as_object(
        yaml_fast.safe_load((directory / "component.yml").read_text()), component
    )
    return {e["src"] for e in spec["files"] + spec["outputs"] if "src" in e}


def off_the_floor(component: str, sources: set[str], floor: list[str]) -> set[str]:
    return {
        src
        for src in sources
        if not policy.approval_hits(
            [{"filename": f"hosts/components/{component}/{src}"}], floor
        )
    }


def test_the_approval_list_land_sh_reads_is_the_floor(tmp_path) -> None:
    """Derived from component.yml, so a grant's new file fails here until the list names it."""
    # fact: docs/claude/sessions/claude-code-host-units.md#Autonomous-role contract (`claude-dotfiles-mirror`, the verified dotfiles tag for T2)
    grants = {
        src
        for src in shipped_sources("claude-code")
        if GRANT_SUBJECT.search(src.replace("_", "-"))
    }
    assert {
        f"templates/{UNIT}",
        "files/claude_triage_run.py",
        "files/claude_triage_session.py",
        "files/claude-triage-settings-overlay.json",
        "templates/50-claude-triage.rules.j2",
        "templates/claude-triage-setup.sh.j2",
        "files/claude_restart.py",
        "files/homelab_rootq.py",
        "files/claude_dotfiles_mirror.py",
        "files/claude_config_render.py",
    } <= grants
    off = off_the_floor("claude-code", grants, floor_prefixes(tmp_path))
    assert off == set(SHIPPED_OFF_THE_FLOOR)


# No such file exists, so only the list can catch a PR that adds one. Python runs the customize
# modules at interpreter start, before any landing check.
ABSENT = [
    "uv.toml",
    "scripts/sitecustomize.py",
    "scripts/usercustomize.py",
    "scripts/sitecustomize/__init__.py",
]
# What no component.yml census derives: the lander's own files, and grant points outside them.
LANDER_FILES = [
    f"hosts/components/claude-code/templates/{PATHS}",
    f"hosts/components/claude-code/templates/{PINS}",
    "hosts/components/claude-code/templates/claude-triage-pins.j2",
    "hosts/components/claude-code/component.yml",
    "hosts/components/renovate-agent/templates/renovate-agent-pins.j2",
    "hosts/components/renovate-agent/component.yml",
    "hosts/components/host-lib/component.yml",
    "hosts/components/host-hardening/templates/10-timestamp",
    "hosts/components/sshd/component.yml",
    "hosts/lib/claude_config_lock.py",
    "hosts/lib/renovate_identity.py",
    "scripts/deploy_tools/land.sh",
    "scripts/deploy_tools/land.py",
    "scripts/deploy_tools/land_lib/policy.py",
    "pyproject.toml",
    "uv.lock",
    ".python-version",
    ".github/workflows/ci.yml",
    "secrets/.sops.yaml",
    "secrets/values/airflow_ha_token.sops.env",
    "k8s/roles/cluster-base/builder.py",
]


@pytest.mark.parametrize("path", [*LANDER_FILES, *ABSENT])
def test_a_pr_changing_the_lander_needs_the_operator(path, tmp_path) -> None:
    assert (REPO / path).is_file() is (path not in ABSENT), "update the list"
    assert policy.approval_hits([{"filename": path}], floor_prefixes(tmp_path)) == [
        path
    ]


OFF_THE_FLOOR = [
    "docs/deploy/landing/landing.md",
    "hosts/components/claude-code/defaults/main.yml",
    "hosts/components/renovate-agent/defaults/main.yml",
    "hosts/daniel-box/vars.yml",
]


@pytest.mark.parametrize("path", OFF_THE_FLOOR)
def test_a_pr_off_the_floor_lands_without_the_operator(path, tmp_path) -> None:
    assert (REPO / path).is_file(), f"{path} moved; update this list"
    assert policy.approval_hits([{"filename": path}], floor_prefixes(tmp_path)) == []


# What the Renovate agent's package ships that may change without the operator, and why.
RENOVATE_AGENT_SHIPPED_OFF_THE_FLOOR = {
    # The disarmed marker only quiets two alerts; arming is the inventory flag's decision.
    "templates/renovate-agent-disarmed.prom": "a metrics marker that grants nothing",
}


def test_every_file_the_renovate_agent_ships_is_on_the_floor(tmp_path) -> None:
    """A file added to the package lands off the floor unless someone remembers the list."""
    shipped = shipped_sources("renovate-agent")
    assert "files/renovate_agent.py" in shipped and "templates/ctl.env.j2" in shipped
    off = off_the_floor("renovate-agent", shipped, floor_prefixes(tmp_path))
    assert off == set(RENOVATE_AGENT_SHIPPED_OFF_THE_FLOOR)


def profile_exports(lander_enabled: bool) -> dict[str, str]:
    rendered = render_component_text(
        "claude-code",
        "agent-user-profile.j2",
        {"claude_code_lander_enabled": lander_enabled},
    )
    return dict(
        line.removeprefix("export ").split("=", 1)
        for line in rendered.splitlines()
        if line.startswith("export ")
    )


def test_the_agents_land_sh_hands_off_to_the_unit_the_rule_lets_it_start() -> None:
    name = profile_exports(True)[options.HANDOFF_ENV]
    component: dict = as_object(
        yaml_fast.safe_load(COMPONENT.read_text()), "component.yml"
    )
    files: list[dict] = as_object_list(component["files"], "files")
    shipped = {entry["src"]: entry["dst"] for entry in files if "src" in entry}
    assert shipped[f"templates/{UNIT}"] == f"/usr/lib/systemd/system/{name}@.service"
    assert rule_pattern(render_component_text("claude-code", RULE)).search(
        f"{name}@3633.service"
    )
    rendered = unit()
    assert directive(rendered, "StateDirectory") == [name]
    (exec_start,) = directive(rendered, "ExecStart")
    argv = shlex.split(exec_start)
    verdict = argv[argv.index("--verdict-file") + 1]
    assert verdict == str(handoff.STATE_ROOT / name / "%i.verdict")


def test_land_sh_ends_its_landing_before_systemd_kills_the_unit() -> None:
    """The flock wait comes out of TimeoutStartSec before land.sh starts its own clock.

    The reboot window can move the promotion wait's cap past LAND_DEADLINE by up to
    LAND_WINDOW_GRACE, so the unit's limit covers both.
    """
    rendered = unit()
    (timeout,) = directive(rendered, "TimeoutStartSec")
    hours = re.fullmatch(r"(\d+)h", timeout)
    assert hours, f"expected a span in hours, got {timeout!r}"
    (flock_wait,) = re.findall(r"flock -w (\d+) ", directive(rendered, "ExecStart")[0])
    deadline = int(environment(rendered)[options.DEADLINE_ENV])
    grace = int(environment(rendered)[options.WINDOW_GRACE_ENV])
    assert 0 < deadline + grace <= int(hours.group(1)) * 3600 - int(flock_wait)
