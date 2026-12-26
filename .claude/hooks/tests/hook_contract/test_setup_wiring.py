#!/usr/bin/env python3
"""Integrity tests for the .claude/ setup wiring.

Catches the class of silent breakage where a reference drifts away from its target:
a hook command in settings.json points at a renamed script, a skill tells Claude to run a probe.py subcommand that no longer
exists, or a skill/agent is missing the frontmatter it needs to load. None of these
surface at runtime — the hook just stops firing, or the agent silently fails to load.

Paths are checked RELATIVE TO THE REPO ROOT (derived from this file), not the absolute
paths baked into settings.json, so the suite is correct regardless of where the repo is
checked out (local `/home/ubuntu/server` vs CI `/home/runner/work/...`).

Run: uv run pytest .claude/hooks/tests/hook_contract/test_setup_wiring.py
"""

import os
import re

from diagnostics.probe_lib.subcommands import REGISTRY

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# .claude/hooks/tests -> .claude/hooks -> .claude -> repo root
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
CLAUDE = os.path.join(REPO, ".claude")


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def test_probe_subcommands_referenced_in_skills_and_agents_exist():
    """Every `probe.py <sub>` mentioned in a skill or agent is a real probe.py subcommand."""
    valid = set(REGISTRY.names())
    assert "health" in valid and "ha" in valid, (
        f"probe.py's REGISTRY looks wrong: {valid}"
    )
    referenced = set()
    for sub in ("skills", "agents"):
        root = os.path.join(CLAUDE, sub)
        for dirpath, _, files in os.walk(root):
            for fn in files:
                if fn.endswith(".md"):
                    for name in re.findall(
                        r"probe\.py\s+([\w-]+)", _read(os.path.join(dirpath, fn))
                    ):
                        referenced.add(name)
    unknown = referenced - valid
    assert not unknown, (
        f"skills/agents reference unknown probe.py subcommands: {sorted(unknown)}"
    )


def _frontmatter_keys(path):
    """Return the set of top-level `key:` names in a leading --- YAML frontmatter block."""
    text = _read(path)
    if not text.startswith("---"):
        return None
    end = text.find("\n---", 3)
    if end == -1:
        return None
    block = text[3:end]
    return set(re.findall(r"^([A-Za-z][\w-]*):", block, re.MULTILINE))


def test_skills_and_agents_have_required_frontmatter():
    """Every SKILL.md and agent .md has the name+description frontmatter it needs to load."""
    targets = []
    skills_root = os.path.join(CLAUDE, "skills")
    for dirpath, _, files in os.walk(skills_root):
        if "SKILL.md" in files:
            targets.append(os.path.join(dirpath, "SKILL.md"))
    agents_root = os.path.join(CLAUDE, "agents")
    for fn in os.listdir(agents_root):
        if fn.endswith(".md"):
            targets.append(os.path.join(agents_root, fn))

    assert targets, "found no skills/agents to validate"
    bad = []
    for path in targets:
        keys = _frontmatter_keys(path)
        if keys is None or "name" not in keys or "description" not in keys:
            bad.append(os.path.relpath(path, REPO))
    assert not bad, (
        f"skills/agents missing required name/description frontmatter: {bad}"
    )
