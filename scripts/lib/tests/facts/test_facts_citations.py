"""The closed citation grammar: a backticked span is support, rejected, or not a citation."""

import pytest

from lib.git_testing import git, init_repo
from lib.facts.citations import (
    HISTORY_MARKER,
    Citation,
    guard_path_citations,
    line_numbered_citations,
    mask_history,
    node_citations,
    parse_citations,
    repo_citations,
    repo_docs,
    sections,
    spans,
)

_DOC = """intro `scripts/lib/git.py`

## Alpha
alpha text `scripts/lib/gh.py`

### Alpha child
child text

## Beta
beta text
"""


_KUBECTL = "scripts/lib/kubectl.py"
_TEST = "scripts/lib/tests/k8s/test_kubectl.py"
_VARS = "hosts/daniel-box/vars.yml"
_TAGS = "scripts/deploy_tools/land_lib/land_tags.py"


@pytest.mark.parametrize(
    ("form", "span", "path", "selector"),
    [
        ("path", _KUBECTL, _KUBECTL, ""),
        ("path", "k8s/roles/traefik/", "k8s/roles/traefik/", ""),
        ("symbol", f"{_KUBECTL}:run", _KUBECTL, "run"),
        ("yaml", f"{_VARS}:containers_list.0.name", _VARS, "containers_list.0.name"),
        ("test", f"{_TEST}::test_refuses", _TEST, "test_refuses"),
        ("marker", f"{_TAGS}:DECIDED: name the keys", _TAGS, "name the keys"),
    ],
    ids=["file", "directory-keeps-its-slash", "symbol", "yaml", "test", "marker"],
)
def test_each_citation_form_is_clean(form, span, path, selector):
    cites = [Citation(form, span, path, selector)]
    assert parse_citations(f"see `{span}` for it") == (cites, [])


def test_file_line_range_is_flagged():
    cites, (rejected,) = parse_citations("`CLAUDE.md:12-20`")
    assert (cites, rejected.reason) == ([], "file:line")


def test_a_span_outside_the_grammar_is_not_a_citation():
    text = (
        "`sops`, `--dry-run`, `kubectl apply`, `docker-compose.yml`, `127.0.0.1:3100`"
    )
    assert parse_citations(text) == ([], [])


@pytest.mark.parametrize(
    "line,expected",
    [
        (
            "pinned by `tests/k8s/test_x.py::test_the_thing`",
            [("tests/k8s/test_x.py", "test_the_thing")],
        ),
        (
            "    test_deploy_k8s_declarations.py::test_declares_snapshot_claims_agrees,",
            [
                (
                    "test_deploy_k8s_declarations.py",
                    "test_declares_snapshot_claims_agrees",
                )
            ],
        ),
        (
            "both a.py::test_a and `b/c.py::test_b` here",
            [("a.py", "test_a"), ("b/c.py", "test_b")],
        ),
        (
            "```\n`scripts/lib/tests/k8s/test_kubectl.py::test_run`\n```",
            [("scripts/lib/tests/k8s/test_kubectl.py", "test_run")],
        ),
    ],
)
def test_a_prose_node_citation_is_clean(line, expected):
    assert node_citations(line) == expected


_EXTENSIONS = frozenset({"md", "py", "sh", "yml"})


@pytest.mark.parametrize(
    "line,expected",
    [
        (
            "at `k8s/roles/sonarr/tasks/main.yml:12`",
            ["k8s/roles/sonarr/tasks/main.yml"],
        ),
        (
            "spans `scripts/dev/label_worktree.py:10-40`.",
            ["scripts/dev/label_worktree.py"],
        ),
        (
            "both `scripts/a.py:1` and `.claude/hooks/b.sh:22`",
            ["scripts/a.py", ".claude/hooks/b.sh"],
        ),
        ("see `docs/index.md:3` please", ["docs/index.md"]),
    ],
)
def test_a_line_numbered_citation_is_clean(line, expected):
    assert line_numbered_citations(line, _EXTENSIONS) == expected


@pytest.mark.parametrize(
    "line,expected",
    [
        (
            "run `tests/repo/suite/test_leakguard.py` first",
            ["tests/repo/suite/test_leakguard.py"],
        ),
        (
            "pinned by `tests/k8s/test_x.py::test_the_thing`",
            ["tests/k8s/test_x.py"],
        ),
        ("ENFORCED: `tests/repo/_render_gate.py:28`", ["tests/repo/_render_gate.py"]),
        (
            "pinned by `hosts/tests/host_checks/test_aide_check.py::test_x`",
            ["hosts/tests/host_checks/test_aide_check.py"],
        ),
    ],
)
def test_a_guard_path_citation_is_clean(line, expected):
    assert guard_path_citations(line) == expected


def test_sections_are_keyed_by_doc_and_heading():
    got = sections("CLAUDE.md", _DOC)
    assert [s.key for s in got] == [
        "CLAUDE.md#",
        "CLAUDE.md#Alpha",
        "CLAUDE.md#Alpha child",
        "CLAUDE.md#Beta",
    ]


def test_a_section_body_ends_at_the_next_heading_of_any_level():
    alpha = sections("CLAUDE.md", _DOC)[1]
    assert "alpha text" in alpha.body
    assert "child text" not in alpha.body
    assert "beta text" not in alpha.body


def test_a_hash_line_inside_a_fence_is_not_a_heading():
    doc = """## A
fenced code block:
```bash
# not a heading
```
## B
"""
    got = sections("CLAUDE.md", doc)
    assert [s.key for s in got] == ["CLAUDE.md#A", "CLAUDE.md#B"]
    assert "# not a heading" in got[0].body


def _cited_repo(tmp_path):
    """A repo whose `CLAUDE.md` cites one tracked and one untracked file in one section."""
    init_repo(tmp_path)
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "x.txt").write_text("x\n")
    (tmp_path / "a" / "untracked.txt").write_text("y\n")
    (tmp_path / "CLAUDE.md").write_text(
        "## Gate\n`a/x.txt` and `a/untracked.txt`.\n\n## Style\nwhy.\n"
    )
    git(tmp_path, "add", "CLAUDE.md", "a/x.txt")
    return tmp_path


def test_repo_citations_keeps_a_tracked_path_citation(tmp_path):
    by_unit = repo_citations(_cited_repo(tmp_path))
    assert [c.raw for c in by_unit["CLAUDE.md#Gate"]] == ["a/x.txt"]
    assert by_unit["CLAUDE.md#Style"] == []


def test_repo_docs_lists_every_tracked_instruction_file(tmp_path):
    init_repo(tmp_path)
    tracked = [
        ".claude/agents/reviewer.md",
        ".claude/rules/facts.md",
        ".claude/skills/deploy/SKILL.md",
        "CLAUDE.md",
        "role/CLAUDE.md",
    ]
    not_docs = [".claude/skills/deploy/notes.md", "docs/page.md", "role/README.md"]
    for rel in [*tracked, *not_docs, "untracked/CLAUDE.md"]:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("# doc\n")
    git(tmp_path, "add", *tracked, *not_docs)
    assert repo_docs(tmp_path) == [tmp_path / rel for rel in tracked]


def test_a_history_bullet_is_masked_and_its_neighbours_are_not():
    """A wrapped bullet's continuation lines go with it; the bullets either side stay."""
    text = (
        "- **Flux applies it.** The renderer emits `templates/`.\n"
        f"- {HISTORY_MARKER} until the flip, a probe Job rendered into\n"
        "  `/etc/rancher/k3s/manifests/media-volume-probe` and ran on every deploy. The\n"
        "  flip deleted `tasks/sync.yml`, seeded once, at the 2026-08 migration.\n"
        "- Directory `mode:` is deliberately unset on the host paths.\n"
    )
    masked = mask_history(text)
    assert "seeded once, at the 2026-08 migration" not in masked
    assert "tasks/sync.yml" not in masked
    assert "media-volume-probe" not in masked
    assert "Flux applies it." in masked
    assert "Directory `mode:` is deliberately unset" in masked
    assert masked.count("\n") == text.count("\n")


def test_a_history_paragraph_ends_at_the_blank_line():
    text = f"{HISTORY_MARKER} gone.** It used `x_y`.\nStill `x_y`.\n\nLive `a_b`.\n"
    assert spans(mask_history(text)) == ["a_b"]


def test_the_marker_mid_sentence_is_prose():
    text = f"See the {HISTORY_MARKER} bullet.** `a_b`\n- the {HISTORY_MARKER}** `c_d`\n"
    assert mask_history(text) == text
