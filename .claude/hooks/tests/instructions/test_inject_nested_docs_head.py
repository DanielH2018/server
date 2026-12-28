#!/usr/bin/env python3
"""Tests for inject-nested-docs' head form: a doc over the payload budget.

It reuses the fixture repo of test_inject_nested_docs.py, so a doc here is written over the
fixture's small role doc to push it over the budget.

Run: uv run pytest .claude/hooks/tests/instructions/test_inject_nested_docs_head.py
"""

import os
import re

import test_inject_nested_docs as base

# Bound by assignment so test arguments naming it do not trip F811.
repo = base.repo
RULE, _build, _mod = base.RULE, base._build, base._mod


def _big_doc():
    """A role doc over the budget: an opening section, then two sections past the cut."""
    return (
        "# Big role\n\n## At a glance\n\nthe opening rule\n\n"
        + (("filler " * 12).rstrip() + "\n") * 2000
        + "## Section two\n\nlate rule\n\n## Section three\n"
    )


def test_a_doc_under_the_cap_but_over_what_the_preamble_leaves_is_a_head(repo):
    """A doc in the gap between the payload left and INLINE_MAX_CHARS must not be deferred forever."""
    line = ("gap filler words here " * 5).rstrip() + "\n"
    text = "# Gap doc\n\nthe opening rule\n\n## More\n\n" + line * 66
    # Few lines and many chars, so only the char budget decides between whole and head.
    assert text.count("\n") < _mod.INLINE_MAX_LINES // 2
    assert (
        _mod.INLINE_MAX_CHARS - len(_mod._PREAMBLE) < len(text) < _mod.INLINE_MAX_CHARS
    )
    (repo / "k8s" / "roles" / "foo" / "CLAUDE.md").write_text(text)
    context, chosen = _build(repo, "cat k8s/roles/foo/templates/deployment.yaml.j2")
    assert "k8s/roles/foo/CLAUDE.md" in [d for d, _ in chosen]
    assert "the opening rule" in context


def test_a_doc_over_the_budget_is_injected_as_its_head(repo):
    """Headings alone are rarely enough, so an over-budget doc ships its head text."""
    (repo / "k8s" / "roles" / "foo" / "CLAUDE.md").write_text(_big_doc())
    context, chosen = _build(repo, "cat k8s/roles/foo/templates/deployment.yaml.j2")
    assert "k8s/roles/foo/CLAUDE.md" in [d for d, _ in chosen]
    assert "## At a glance" in context and "the opening rule" in context
    assert "filler filler" in context
    assert "Read `k8s/roles/foo/CLAUDE.md`" in context
    assert len(context) < _mod.INLINE_MAX_CHARS
    assert context.count("\n") < _mod.INLINE_MAX_LINES
    # A section past the cut is named, not silently dropped.
    assert "NOT shown above" in context
    assert "## Section two" in context and "## Section three" in context
    assert "late rule" not in context


def test_a_rule_beside_an_over_budget_role_doc_is_flagged(repo):
    """A head that spends the payload first would defer a short rule to a later command that
    may never run."""
    (repo / "k8s" / "roles" / "foo" / "CLAUDE.md").write_text(_big_doc())
    context, chosen = _build(
        repo, "sed -i s/a/b/ k8s/roles/foo/templates/deployment.yaml.j2"
    )
    assert sorted(d for d, _ in chosen) == [
        ".claude/rules/ansible.md",
        "k8s/roles/foo/CLAUDE.md",
    ]
    assert "# Rule body" in context and "the opening rule" in context
    assert len(context) < _mod.INLINE_MAX_CHARS
    assert context.count("\n") < _mod.INLINE_MAX_LINES


def test_a_rule_too_big_to_leave_the_head_its_floor_is_deferred(repo):
    """The near miss: a rule that would push the head under its floor waits, the head lands."""
    (repo / "k8s" / "roles" / "foo" / "CLAUDE.md").write_text(_big_doc())
    (repo / ".claude" / "rules" / "ansible.md").write_text(
        RULE + "rule line of text here, padded out to a longer width\n" * 110
    )
    assert _mod.head_floor(str(repo), ".claude/rules/ansible.md", "x") is None
    context, chosen = _build(
        repo, "sed -i s/a/b/ k8s/roles/foo/templates/deployment.yaml.j2"
    )
    assert [d for d, _ in chosen] == ["k8s/roles/foo/CLAUDE.md"]
    assert "the opening rule" in context


def test_the_head_floor_is_the_smallest_budget_render_accepts(repo):
    """`head_floor` and `_head_block` share their arithmetic; this fails if they drift."""
    (repo / "k8s" / "roles" / "foo" / "CLAUDE.md").write_text(_big_doc())
    args = (str(repo), "k8s/roles/foo/CLAUDE.md", "k8s/roles/foo")
    chars, lines = _mod.head_floor(*args)
    assert _mod.render(*args, chars, lines) is not None
    assert _mod.render(*args, chars - 1, lines) is None
    assert _mod.render(*args, chars, lines - 1) is None


FOO_DOC = "k8s/roles/foo/CLAUDE.md"
FOO_FILE = "k8s/roles/foo/templates/deployment.yaml.j2"


def test_notice_for_a_line_limited_doc_states_the_line_budget(repo):
    """Cut by the line limit while well under the char limit, so the line budget is the one named."""
    lines = [f"- line {i}" for i in range(200)]
    (repo / FOO_DOC).write_text("\n".join(lines) + "\n")
    context, chosen = _build(repo, f"cat {FOO_FILE}")
    ((doc, trigger),) = chosen
    header = _mod._header(doc, trigger)
    (notice,) = [ln for ln in context.splitlines() if ln.startswith("This file is")]
    stated = re.search(r"over the (\d+)-line", notice)
    assert stated and "200 lines" in notice and "-char" not in notice, notice
    budget = int(stated.group(1))
    assert _mod._fits_inline("\n".join(lines[:budget]), header)
    assert not _mod._fits_inline("\n".join(lines[: budget + 1]), header)


CLAUDE_CODE_DOC = "hosts/components/claude-code/CLAUDE.md"


def test_the_claude_code_head_gives_every_autonomous_role_contract_a_rule_line():
    """The contracts sit past the cut, so each unit's own rule line must land in the head."""
    with open(os.path.join(base._REPO, CLAUDE_CODE_DOC), encoding="utf-8") as fh:
        text = fh.read()
    headings = re.findall(r"^## Autonomous-role contract \((.*)$", text, re.MULTILINE)
    units = [unit for heading in headings for unit in re.findall(r"`([^`]+)`", heading)]
    assert "claude-triage@" in units and len(units) >= 13
    block = _mod.render(
        base._REPO,
        CLAUDE_CODE_DOC,
        CLAUDE_CODE_DOC,
        _mod.INLINE_MAX_CHARS - len(_mod._PREAMBLE),
        _mod.INLINE_MAX_LINES - _mod._PREAMBLE.count("\n"),
    )
    assert block is not None
    rule_lines = [
        line
        for line in block.split(_mod._CUT_LINE)[0].splitlines()
        if line.startswith("  - `")
    ]
    assert [u for u in units if not any(f"`{u}`" in line for line in rule_lines)] == []
