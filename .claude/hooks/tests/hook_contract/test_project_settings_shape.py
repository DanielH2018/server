"""Guards the shape of this repo's checked-in `.claude/settings.json`.

A `permissions.allow` entry here is a standing grant carried by the repository, so it
reaches every operator who opens the repo rather than only the person who wrote it.

Every allowed `kubectl` verb must be read-only. Write verbs here would be inert, because
the cluster credential is a read-only ServiceAccount and RBAC refuses every one of them,
and because `autoMode.classifyAllShell` suspends `Bash()` allow rules and hands the whole
line to the classifier. Neither protection is a property of this file. Manual mode runs no
classifier, and a widened credential is exactly the change that would make the grant live
-- so the grant would start mattering at the moment it was most dangerous, with nothing
here having changed. Ansible is the write path to this cluster; see
docs/claude/claude-shell-permissions.md.

A disabled plugin reaches every operator too, so each one is named here with its reason.
A `permissions.deny` entry takes a claude.ai connector's tools out of every session here.
"""

import json
import re
from fnmatch import fnmatchcase
from pathlib import Path


SETTINGS = Path(__file__).resolve().parents[3] / "settings.json"

# Any verb outside this list fails the test below.
READ_ONLY_VERBS = frozenset(
    {
        "get",
        "logs",
        "describe",
        "top",
        "explain",
        "events",
        "api-resources",
        "api-versions",
        "version",
        "diff",
        "wait",
        "auth",
        "cluster-info",
    }
)

BASH_RULE = re.compile(r"^Bash\((?P<body>.*)\)$")


def allow_rules() -> list[str]:
    data = json.loads(SETTINGS.read_text())
    return list(data.get("permissions", {}).get("allow", []))


def kubectl_verb(rule: str) -> str | None:
    """The verb a `Bash(kubectl <verb> ...)` rule grants, or None if it is not one."""
    match = BASH_RULE.match(rule)
    if match is None:
        return None
    words = match.group("body").split()
    if len(words) < 2 or words[0] != "kubectl":
        return None
    return words[1]


def test_every_allowed_kubectl_verb_is_read_only():
    granted = {v for v in (kubectl_verb(r) for r in allow_rules()) if v is not None}
    writes = sorted(granted - READ_ONLY_VERBS)
    assert not writes, (
        f"{SETTINGS} allows kubectl write verb(s) {writes}. Ansible is the write path to "
        "this cluster; a standing grant here reaches every operator who opens the repo "
        "and becomes live the moment the read-only ServiceAccount is widened. Add the "
        "verb to READ_ONLY_VERBS only if it genuinely reads."
    )


def test_the_read_only_check_rejects_a_write_verb():
    """The RED half. Without it, a check that stopped matching would look clean."""
    assert kubectl_verb("Bash(kubectl apply *)") == "apply"
    assert "apply" not in READ_ONLY_VERBS


# Disabling a plugin removes its skills from every session in this repo, and nothing says so.
PLUGINS_ALLOWED_TO_BE_DISABLED: frozenset[str] = frozenset()


def disabled_plugins(data: dict) -> set[str]:
    """Every plugin the given settings object switches off for sessions in this repo."""
    return {
        name
        for name, enabled in data.get("enabledPlugins", {}).items()
        if enabled is False
    }


def test_no_plugin_is_disabled_here_without_a_reason_on_the_list():
    unexplained = sorted(
        disabled_plugins(json.loads(SETTINGS.read_text()))
        - PLUGINS_ALLOWED_TO_BE_DISABLED
    )
    assert not unexplained, (
        f"{SETTINGS} disables {unexplained} for every session in this repo, and nothing in a "
        "session says so. Keep a disable only with its reason in the commit message, then name "
        "the plugin in PLUGINS_ALLOWED_TO_BE_DISABLED."
    )


def test_the_disable_check_would_catch_an_unlisted_plugin():
    """The RED half. The check reads `false` only, so `true` and absence both pass."""
    unlisted = "unlisted-plugin@some-marketplace"
    assert disabled_plugins({"enabledPlugins": {unlisted: False}}) == {unlisted}
    assert unlisted not in PLUGINS_ALLOWED_TO_BE_DISABLED


def denied(tool: str) -> bool:
    data = json.loads(SETTINGS.read_text())
    return any(fnmatchcase(tool, rule) for rule in data["permissions"].get("deny", []))


def test_the_office_calendar_and_drive_connectors_are_blocked():
    servers = (
        "Microsoft_365",
        "Google_Calendar",
        "Google_Drive",
        "Google_Docs",
        "Google_Sheets",
        "Google_Slides",
        "Claude_Docs",
    )
    open_here = [s for s in servers if not denied(f"mcp__claude_ai_{s}__read")]
    assert not open_here


def test_gmail_and_obsidian_stay_available():
    assert not denied("mcp__claude_ai_Gmail__send_message")
    assert not denied("mcp__claude_ai_Obsidian_Vault__read_note")
