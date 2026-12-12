"""A case's `must_match` patterns name only files the agent under test can cite.

An answer cites what it was shown, so a pattern that names a file the agent never sees fails a
correct answer on its regex. A path move that edits a case's input and leaves its pattern does
exactly that, and the case then scores by chance instead of on its verdict.
"""

import functools
import json
import re

from lib.facts.citations import tracked_files
from lib.repo_paths import REPO
from test_eval_cases import AGENTS_DIR, CASES_DIR, SKILLS_DIR, _all_case_files, _strings

# A file name a must_match pattern spells literally, with each dot escaped: `compose\.yaml\.j2`.
_PATTERN_FILE_RE = re.compile(
    r"[A-Za-z0-9_-]+(?:\\\.[A-Za-z0-9_-]+)*\\\.(?:md|ya?ml|j2|py|sh|json|toml|conf)\b"
)


@functools.cache
def _tracked_names() -> frozenset[str]:
    """Every tracked path with each trailing run of its segments, as `a/b.py` and `b.py`."""
    return frozenset(
        "/".join(parts[i:])
        for parts in (p.split("/") for p in tracked_files(REPO))
        for i in range(len(parts))
    )


def _target_text(agent: str) -> str:
    """The skill or agent definition a case runs, which can name tools its input never shows."""
    for path in (SKILLS_DIR / agent / "SKILL.md", AGENTS_DIR / f"{agent}.md"):
        if path.exists():
            return path.read_text()
    return ""


def uncited_pattern_files(obj: dict, tracked: frozenset[str] | None = None) -> set[str]:
    """File names a `must_match` pattern requires that nothing the agent sees can supply.

    An answer cites a file its input names, a tool its own skill or agent file names, or a
    file the repo holds. A pattern naming anything else can only match by accident.
    """
    known = tracked if tracked is not None else _tracked_names()
    shown = "\n".join(_strings(obj.get("input", ""))) + _target_text(
        obj.get("agent", "")
    )
    return {
        name
        for pattern in obj.get("assert", {}).get("must_match", [])
        for name in (m.replace("\\.", ".") for m in _PATTERN_FILE_RE.findall(pattern))
        if name not in shown and name not in known
    }


def _citing(pattern: str) -> dict:
    return {
        "agent": "no-such-agent",
        "input": "Evidence: `hosts/daniel-pi/vars.yml:48` and the role CLAUDE.md.",
        "assert": {"must_match": ["REFUTED", pattern], "must_not_match": []},
    }


def test_a_pattern_naming_files_the_agent_sees_is_clean():
    case = _citing(r"(CLAUDE\.md|daniel-pi/vars\.yml|land\.sh)")
    assert uncited_pattern_files(case, tracked=frozenset({"land.sh"})) == set()


def test_a_pattern_naming_a_moved_file_is_flagged():
    case = _citing(r"(CLAUDE\.md|docker-compose\.yml\.j2|daniel-pi\.yml)")
    assert uncited_pattern_files(case, tracked=frozenset()) == {
        "docker-compose.yml.j2",
        "daniel-pi.yml",
    }


def test_no_must_match_pattern_names_a_file_the_agent_cannot_see():
    cases = {f: json.loads(f.read_text()) for f in _all_case_files()}
    # A scan that reads no file name would pass vacuously; skeptic/001 requires a citation.
    skeptic = cases[CASES_DIR / "skeptic/001-refuted-with-evidence.json"]
    assert any(_PATTERN_FILE_RE.search(p) for p in skeptic["assert"]["must_match"]), (
        "skeptic/001 no longer names a file in must_match, so this scan checks nothing"
    )
    stale = {
        str(f.relative_to(CASES_DIR)): sorted(uncited_pattern_files(obj))
        for f, obj in cases.items()
        if uncited_pattern_files(obj)
    }
    assert not stale, (
        f"must_match patterns require file names that neither the case's input, its agent's "
        f"definition nor the repo holds: {stale}. A correct answer cannot cite them, so the "
        "case fails on its regex whatever the verdict. Rename each to the file the input names."
    )
