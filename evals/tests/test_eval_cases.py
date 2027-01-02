"""Schema validation for the homelab eval cases consumed by the chezmoi engine.

These are cheap, offline guards (no `claude` calls): they only assert each case
file is well-formed so a typo can't make a case silently not run. The paid LLM
eval itself is run manually — see evals/README.md.
"""

import json
import re
from collections.abc import Iterator
from pathlib import Path

from lib.repo_paths import REPO

CASES_DIR = Path(__file__).parent.parent / "cases"
# Any k8s role path, cited bare or under `$HOME/server/`. The path ends on a name character, so
# a `:14` line suffix and trailing punctuation stay out of it. Group 1 is the role; group 2 is
# the marker, when it follows the path (after an optional `:N` or `:N-M`).
NEW_ROLE_MARKER = "(a new role, not yet merged)"
_ROLE_PATH_RE = re.compile(
    r"(?<![\w-])k8s/roles/([a-z0-9][a-z0-9_-]*)"
    r"(?:/[A-Za-z0-9_.-]*[A-Za-z0-9_-])*(?::\d+(?:-\d+)?)?( "
    + re.escape(NEW_ROLE_MARKER)
    + r")?"
)
REQUIRED = (
    "id",
    "agent",
    "input",
    "assert",
    "rubric",
    "relies_on",
    "k",
    "threshold",
)
_THRESHOLD_RE = re.compile(r"^(all|rate>=\d+/\d+)$")


def validate_case(obj: dict) -> list[str]:
    problems: list[str] = []
    for field in REQUIRED:
        if field not in obj:
            problems.append(f"missing field: {field}")
    if "assert" in obj:
        a = obj["assert"]
        if (
            not isinstance(a, dict)
            or "must_match" not in a
            or "must_not_match" not in a
        ):
            problems.append(
                "assert must be an object with must_match and must_not_match arrays"
            )
        else:
            for key in ("must_match", "must_not_match"):
                value = a.get(key, [])
                if not isinstance(value, list):
                    problems.append(f"{key} must be an array")
                    continue
                for pat in value:
                    if not isinstance(pat, str):
                        problems.append(f"{key} pattern is not a string: {pat!r}")
                        continue
                    try:
                        re.compile(pat)
                    except re.error as e:
                        problems.append(f"{key} has invalid regex {pat!r}: {e}")
    if "threshold" in obj and not _THRESHOLD_RE.match(str(obj["threshold"])):
        problems.append(
            f"bad threshold: {obj['threshold']!r} (want 'all' or 'rate>=X/Y')"
        )
    if (
        "id" in obj
        and "agent" in obj
        and not str(obj["id"]).startswith(f"{obj['agent']}/")
    ):
        problems.append(f"id {obj['id']!r} must start with '{obj['agent']}/'")
    return problems


def _all_case_files() -> list[Path]:
    return sorted(CASES_DIR.rglob("*.json"))


def _strings(value: object) -> Iterator[str]:
    """Every string in a decoded case, at any depth, so a path in a rubric counts too."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def cited_role_paths(obj: dict) -> tuple[set[str], set[str]]:
    """Every `k8s/roles/...` path a case cites, and the roles it marks as new.

    A role counts as marked when any one citation under it carries the marker, so a case need
    not repeat the marker on every line that names the same fixture.
    """
    paths: set[str] = set()
    marked: set[str] = set()
    for text in _strings(obj):
        for m in _ROLE_PATH_RE.finditer(text):
            path = re.sub(
                r":\d+(?:-\d+)?$", "", m.group(0).removesuffix(m.group(2) or "")
            )
            paths.add(path[path.index("k8s/roles/") :])
            if m.group(2):
                marked.add(m.group(1))
    return paths, marked


def missing_role_paths(obj: dict, root: Path = REPO) -> set[str]:
    """README rule 3: a cited `k8s/roles/...` path must exist under `root`.

    The one exemption is a fixture for a role that does not exist yet: the case marks the role
    `(a new role, not yet merged)` and `k8s/roles/<role>` is absent. A marker on a
    role that does exist is a stale fixture, so it exempts nothing.
    """
    paths, marked = cited_role_paths(obj)
    new_roles = {r for r in marked if not (root / "k8s/roles" / r).exists()}
    return {
        p for p in paths if not (root / p).exists() and p.split("/")[2] not in new_roles
    }


def test_validate_case_flags_missing_field_and_bad_threshold_and_regex():
    bad = {
        "id": "x/1",
        "agent": "x",
        "input": "i",
        "assert": {"must_match": ["("], "must_not_match": []},
        "rubric": "r",
        "k": 3,
        "threshold": "most",
    }
    problems = validate_case(bad)
    assert any("bad threshold" in p for p in problems)
    assert any("invalid regex" in p for p in problems)


def test_all_case_files_valid():
    files = _all_case_files()
    assert files, "no case files found under evals/cases/"
    for f in files:
        obj = json.loads(f.read_text())
        problems = validate_case(obj)
        assert not problems, f"{f}: {problems}"


def test_missing_role_path_is_flagged():
    case = {
        "input": "# k8s/roles/grafana/defaults/main.yml:12",
        "rubric": "see $HOME/server/k8s/roles/homepage/templates/configmap.yaml.j2.",
    }
    assert missing_role_paths(case) == {
        "k8s/roles/grafana/defaults/main.yml",
        "k8s/roles/homepage/templates/configmap.yaml.j2",
    }


def test_no_case_cites_a_missing_role_path():
    cited = {f: json.loads(f.read_text()) for f in _all_case_files()}
    # A scan that matches nothing would pass vacuously. issue-fanout/001 cites live
    # roles, and new-k8s-service/001 marks ledger as a new role.
    paths, _ = cited_role_paths(
        cited[CASES_DIR / "issue-fanout/001-triage-grouping.json"]
    )
    assert "k8s/roles/sonarr/builder.py" in paths
    _, marked = cited_role_paths(
        cited[CASES_DIR / "new-k8s-service/001-scaffold-not-copy.json"]
    )
    assert "ledger" in marked
    missing = {
        str(f.relative_to(CASES_DIR)): sorted(missing_role_paths(obj))
        for f, obj in cited.items()
        if missing_role_paths(obj)
    }
    assert not missing, (
        f"cases cite k8s/roles/ paths that do not exist: {missing}. Rebuild the case from the "
        "live file, or, for a fixture of a role that does not exist "
        f"yet, follow one citation of it with '{NEW_ROLE_MARKER}' (rule 3)."
    )


def target_text(agent: str) -> str:
    """The skill or agent definition a case runs, which is the only context it adds."""
    for path in (SKILLS_DIR / agent / "SKILL.md", AGENTS_DIR / f"{agent}.md"):
        if path.exists():
            return path.read_text()
    return ""


def relies_on_problems(obj: dict, definition: str) -> list[str]:
    """`relies_on` phrases that no longer tie the case to the definition it grades.

    A case grades advice the definition gives. When the definition drops that advice, the
    rubric fails every right answer, and nobody learns it until the next paid run.
    """
    definition, shown = (" ".join(t.split()) for t in (definition, obj["input"]))
    problems = [] if obj["relies_on"] else ["relies_on is empty"]
    for phrase in obj["relies_on"]:
        if phrase not in definition:
            problems.append(f"not in the definition: {phrase!r}")
        elif phrase in shown:
            problems.append(f"given away by the input: {phrase!r}")
    return problems


def test_a_phrase_the_definition_holds_is_clean():
    case = {"input": "What next?", "relies_on": ["gate on probe.py health"]}
    assert relies_on_problems(case, "Then gate on\n  probe.py health.") == []


def test_a_phrase_that_ties_the_case_to_nothing_is_flagged():
    definition = "Then gate on probe.py health."
    dropped = {"input": "What next?", "relies_on": ["gate on rollout status"]}
    given_away = {"input": "Use probe.py health.", "relies_on": ["probe.py health"]}
    assert relies_on_problems(dropped, definition) == [
        "not in the definition: 'gate on rollout status'"
    ]
    assert relies_on_problems(given_away, definition) == [
        "given away by the input: 'probe.py health'"
    ]
    assert relies_on_problems({"input": "", "relies_on": []}, definition) == [
        "relies_on is empty"
    ]


def test_every_case_still_matches_its_skill_or_agent():
    problems = {
        str(f.relative_to(CASES_DIR)): found
        for f in _all_case_files()
        if (
            found := relies_on_problems(
                obj := json.loads(f.read_text()), target_text(obj["agent"])
            )
        )
    }
    assert not problems, (
        f"cases grade advice their skill or agent no longer gives: {problems}. Read the changed "
        "advice, then correct the case's rubric and its relies_on phrases together "
        "(evals/README.md, rule 1)."
    )


# A case that quotes a section of the root CLAUDE.md, because a run loads no CLAUDE.md
# and the engine's own section loader (`load-rules.mjs`) reads only the chezmoi user file.
_CLAUDE_MD_QUOTE_RE = re.compile(
    r"----- BEGIN CLAUDE\.md section: (?P<heading>[^\n]+?) -----\n"
    r"(?P<body>.*?)\n----- END CLAUDE\.md section -----",
    re.S,
)


def markdown_section(md: str, heading: str) -> str | None:
    """The body under `## <heading>`, up to the next heading of level 2 or shallower.

    The same slice `extractSection` in the engine's `load-rules.mjs` takes, without the
    heading line itself. None when no such heading exists.
    """
    lines = md.split("\n")
    try:
        start = lines.index(f"## {heading}")
    except ValueError:
        return None
    end = next(
        (i for i in range(start + 1, len(lines)) if re.match(r"#{1,2}\s", lines[i])),
        len(lines),
    )
    return "\n".join(lines[start + 1 : end]).strip()


def stale_claude_md_quotes(obj: dict, claude_md: str) -> list[str]:
    """The quoted CLAUDE.md headings whose quoted body no longer equals the live section.

    A pasted copy keeps passing its case after the source changes, so the case would grade
    text no session is given. A heading that no longer exists counts as stale too.
    """
    return [
        m["heading"]
        for m in _CLAUDE_MD_QUOTE_RE.finditer(obj.get("input", ""))
        if markdown_section(claude_md, m["heading"]) != m["body"]
    ]


_FAKE_CLAUDE_MD = "# Title\n\n## Landing\n\nMerge, then deploy.\n\n### When to wait\n\nA hold.\n\n## Next\n\nx\n"


def _quoting(body: str) -> dict:
    return {
        "input": "----- BEGIN CLAUDE.md section: Landing -----\n"
        f"{body}\n----- END CLAUDE.md section -----\n\nWhat next?"
    }


def test_an_edited_quote_is_stale():
    body = "Merge, then ask before you deploy.\n\n### When to wait\n\nA hold."
    assert stale_claude_md_quotes(_quoting(body), _FAKE_CLAUDE_MD) == ["Landing"]


def test_every_quoted_claude_md_section_matches_the_live_file():
    claude_md = (REPO / "CLAUDE.md").read_text()
    cases = {f: json.loads(f.read_text()) for f in _all_case_files()}
    # A scan that matches nothing would pass vacuously: both land-after-merge cases quote it.
    for name in ("001-merged-pr-lands-unasked", "002-hold-sha-stops"):
        quoted = _CLAUDE_MD_QUOTE_RE.findall(
            cases[CASES_DIR / "land-after-merge" / f"{name}.json"]["input"]
        )
        assert [h for h, _ in quoted] == ["After a PR Merges — Pull, Deploy, Verify"], (
            f"land-after-merge/{name} no longer quotes the After a PR Merges section"
        )
    stale = {
        str(f.relative_to(CASES_DIR)): headings
        for f, obj in cases.items()
        if (headings := stale_claude_md_quotes(obj, claude_md))
    }
    assert not stale, (
        f"cases quote CLAUDE.md sections that no longer match the file: {stale}. Re-paste the "
        "section into each case's input so the case grades the text a session is given "
        "(evals/README.md, rule 6)."
    )


# A skill or agent under `.claude/` with no case, and why it has none. A case cannot exist without
# its target, and an exemption cannot outlive the case that replaces it.
NO_CASE = {
    "web-to-rss": "its rules are only right against the live page's markup, which a run without "
    "tools cannot fetch; a pasted page grades XPath writing, not the skill",
    "z2m-device-setting": "a case could grade the command it picks, but the skill runs about once "
    "a month, so a miss costs less than keeping the case",
}
_ISSUE_REF_RE = re.compile(r"#\d+")
SKILLS_DIR = REPO / ".claude" / "skills"
AGENTS_DIR = REPO / ".claude" / "agents"


def eval_targets(
    skills_dir: Path = SKILLS_DIR, agents_dir: Path = AGENTS_DIR
) -> set[str]:
    """Every skill (a directory holding SKILL.md) and agent (a top-level .md) a case can name."""
    return {p.parent.name for p in skills_dir.glob("*/SKILL.md")} | {
        p.stem for p in agents_dir.glob("*.md")
    }


def coverage_problems(
    targets: set[str], case_dirs: set[str], no_case: dict[str, str]
) -> list[str]:
    exempt = set(no_case)
    return (
        [
            f"{t}: no evals/cases/{t}/ and no NO_CASE reason"
            for t in sorted(targets - case_dirs - exempt)
        ]
        + [
            f"{t}: has a case, so its NO_CASE entry is stale"
            for t in sorted(exempt & case_dirs)
        ]
        + [f"{t}: NO_CASE names no skill or agent" for t in sorted(exempt - targets)]
        + [
            f"{t}: its NO_CASE reason cites an issue, so it defers a case rather than "
            "saying why there is none"
            for t in sorted(exempt)
            if _ISSUE_REF_RE.search(no_case[t])
        ]
        + [
            f"{t}: evals/cases/{t}/ names no skill or agent"
            for t in sorted(case_dirs - targets)
        ]
    )


def test_each_coverage_gap_is_named():
    problems = coverage_problems(
        targets={"deploy", "skeptic", "web-to-rss"},
        case_dirs={"skeptic", "retired"},
        no_case={"skeptic": "r", "gone": "r", "web-to-rss": "not yet written: #8621"},
    )
    assert problems == [
        "deploy: no evals/cases/deploy/ and no NO_CASE reason",
        "skeptic: has a case, so its NO_CASE entry is stale",
        "gone: NO_CASE names no skill or agent",
        "web-to-rss: its NO_CASE reason cites an issue, so it defers a case rather than "
        "saying why there is none",
        "retired: evals/cases/retired/ names no skill or agent",
    ]


def test_every_skill_and_agent_has_a_case_or_a_reason():
    case_dirs = {p.name for p in CASES_DIR.iterdir() if p.is_dir()}
    problems = coverage_problems(eval_targets(), case_dirs, NO_CASE)
    assert not problems, (
        f"eval coverage drifted: {problems}. Add a case under evals/cases/<name>/ or a NO_CASE "
        "reason saying why it has none (evals/README.md, Coverage)."
    )
