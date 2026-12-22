"""The census row that fails a file citing a migration plan the tree no longer holds."""

import re
from functools import cache

from _docs_mentions_row import live_text_files
from _row_table import Census, Subject, tracked

# A slice plan by file name, with or without its folder, or a plan folder by path.
_PLAN = re.compile(
    r"(?<![\w-])(?:[dhmrg]\d{1,2}-[a-z0-9-]+|alertmanager-ui-and-readers)\.md\b"
    r"|\bdocs/(?:archive|target-architecture)/(?:[\w-]+/)*"
)


@cache
def _plans_in_the_tree() -> frozenset[str]:
    pages = tracked("docs/*.md")
    folders = {p[: n + 1] for p in pages for n, char in enumerate(p) if char == "/"}
    return frozenset(p.rsplit("/", 1)[1] for p in pages) | folders


def _gone_plans(subject: Subject) -> list[str]:
    return [
        f"line {n} cites {plan}"
        for n, line in enumerate(subject.text.splitlines(), 1)
        for plan in _PLAN.findall(line)
        if plan not in _plans_in_the_tree()
    ]


NO_FILE_CITES_A_DELETED_PLAN = Census(
    name="no-file-cites-a-deleted-plan",
    reason=(
        "The target-architecture plans are deleted once each rule still in force has a live "
        "page, so a file that cites one sends its reader to nothing. Cite the page or the ADR "
        "that states the rule. `docs/archive/README.md` lists where each set's rules went, and "
        "how to search the `archive-2026-12` tag for the history."
    ),
    files=live_text_files,
    offence=_gone_plans,
    red=(
        Subject("a.yaml", "# (docs/archive/render/r0-no-such-plan.md) says so\n"),
        Subject("a.py", "# d0-no-such-plan.md, *Decisions*\n"),
        Subject("a.md", "[M0](../archive/monitoring/m0-no-such-plan.md) has it.\n"),
        Subject("a.sh", "# The plans are in docs/archive/no-such-set/.\n"),
    ),
    green=(
        Subject(
            "a.md", "`docs/archive/` is history, and so is `docs/archive/README.md`\n"
        ),
        Subject("a.py", "# docs/archive/landing-speed.md holds the measurements.\n"),
    ),
    min_matches=1000,
    must_find=frozenset(
        {
            "k8s/roles/loki-homelab/files/rules/homelab-logs.yaml",
            "tests/services/alert_rules/test_alert_runbook_urls.py",
        }
    ),
    allow={
        "docs/target-architecture/docs-guard/g5-shrink-root-claude-md.md": (
            "it names a scratch file of its own; the entry goes with the docs-guard plans"
        ),
        "tests/repo/_archived_plan_citations_row.py": "its red subjects cite plans that never existed",
    },
)
