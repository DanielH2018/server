import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ablate import REPO, agent_source
from ablate_fleet import (
    GENERAL_DESCRIPTION,
    GENERAL_EFFORT,
    GENERAL_MODEL,
    SKILL,
    fleet_agents,
    fleet_arms,
    general_agent,
    memory_store,
    priming,
)

BACKLOG = """# Backlog

## Deferred, by date
deferred row

## Settled findings — do not re-flag
settled row

## Closed without a ruling
closed row
"""


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "docs/reference").mkdir(parents=True)
    (repo / "docs/reference/backlog.md").write_text(BACKLOG)
    skill = repo / ".claude/skills/homelab-review"
    skill.mkdir(parents=True)
    (skill / "accepted-designs.md").write_text("accepted row\n")
    (skill / "SKILL.md").write_text((REPO / SKILL).read_text())
    return repo


def _store(tmp_path: Path, *names: str) -> Path:
    store = tmp_path / "memory"
    store.mkdir()
    for name in names:
        (store / name).write_text(f"body of {name}\n")
    return store


def test_the_fleet_is_the_skills_reviewer_table():
    agents = fleet_agents((REPO / SKILL).read_text())
    assert {
        "security-review",
        "homelab-cicd-reviewer",
        "homelab-docs-freshness-reviewer",
    } <= set(agents)
    assert len(agents) == 6
    for name in agents:
        agent_source(name)


def test_priming_reads_the_standing_list_the_newest_two_ledgers_and_the_settled_rows(
    tmp_path,
):
    store = _store(
        tmp_path,
        "review-standing-decisions.md",
        "review-2026-11-01-state.md",
        "review-2026-11-20-state.md",
        "review-2026-11-20b-state.md",
        "review-2026-12-02-ha-state.md",
    )
    text = priming(store, _repo(tmp_path))
    assert "body of review-standing-decisions.md" in text
    assert "body of review-2026-11-20-state.md" in text
    assert "body of review-2026-11-20b-state.md" in text
    assert "review-2026-11-01-state" not in text
    assert "ha-state" not in text
    assert "accepted row" in text
    assert "settled row" in text
    assert "deferred row" not in text
    assert "closed row" not in text


def test_priming_refuses_a_store_without_the_standing_list(tmp_path):
    store = _store(tmp_path, "review-2026-11-20-state.md")
    with pytest.raises(FileNotFoundError, match=r"review-standing-decisions\.md"):
        priming(store, _repo(tmp_path))


def test_the_general_agent_carries_no_role_and_the_skills_output_contract():
    skill_md = (REPO / SKILL).read_text()
    text = general_agent("homelab-cicd-reviewer", skill_md)
    head, body = text.split("\n---\n", 1)
    assert head.splitlines()[1:] == [
        "name: homelab-cicd-reviewer",
        f"description: {GENERAL_DESCRIPTION}",
        f"model: {GENERAL_MODEL}",
        f"effort: {GENERAL_EFFORT}",
    ]
    assert GENERAL_EFFORT == "medium"
    assert "[GAP]" in body
    assert "CI/CD" in body
    reviewer_body = (
        agent_source("homelab-cicd-reviewer").read_text().split("\n---\n", 1)[1]
    )
    assert reviewer_body.strip().splitlines()[0] not in body


def test_both_arms_carry_the_same_priming_and_differ_only_in_the_agent(tmp_path):
    store = _store(tmp_path, "review-standing-decisions.md")
    originals = {
        "homelab-cicd-reviewer": "---\nname: homelab-cicd-reviewer\nmodel: opus\n---\nCI role body.\n",
        "homelab-container-reviewer": "---\nname: homelab-container-reviewer\nmodel: sonnet\n---\nContainer role body.\n",
    }
    repo = _repo(tmp_path)
    fleet, single = fleet_arms(originals, store, repo)
    primer = priming(store, repo)
    for name in originals:
        assert fleet[name].endswith(primer.rstrip() + "\n")
        assert single[name].endswith(primer.rstrip() + "\n")
        assert "role body" in fleet[name]
        assert "role body" not in single[name]
    cicd, container = single.values()
    assert cicd.replace("homelab-cicd-reviewer", "X") == container.replace(
        "homelab-container-reviewer", "X"
    )


def test_the_memory_store_is_named_for_the_checkout_path():
    assert memory_store(Path("/home/ubuntu/server")) == (
        Path.home() / ".claude/projects/-home-ubuntu-server/memory"
    )
