"""The closed citation grammar: a backticked span is support, rejected, or not a citation."""

import pytest

from lib.git_testing import git, init_repo
from lib.facts.citations import (
    FORMS,
    HISTORY_MARKER,
    Citation,
    Rejected,
    Section,
    guard_path_citations,
    in_tree,
    line_numbered_citations,
    macro_citations,
    mask_history,
    node_citations,
    parse_citations,
    repo_docs,
    sections,
    spans,
    tracked_files,
)

_DOC = """intro `scripts/lib/git.py`

## Alpha
alpha text `scripts/lib/gh.py`

### Alpha child
child text

## Beta
beta text
"""


def _one(text):
    cites, rejects = parse_citations(text)
    assert len(cites) + len(rejects) == 1, (cites, rejects)
    return (cites or rejects)[0]


def _cite(text):
    cites, rejects = parse_citations(text)
    assert len(cites) == 1 and not rejects, (cites, rejects)
    return cites[0]


def _reject(text):
    cites, rejects = parse_citations(text)
    assert len(rejects) == 1 and not cites, (cites, rejects)
    return rejects[0]


def test_path_file_is_clean():
    c = _cite("see `scripts/lib/kubectl.py` for the gate")
    assert c == Citation("path", "scripts/lib/kubectl.py", "scripts/lib/kubectl.py", "")


def test_path_directory_keeps_trailing_slash():
    c = _cite("under `k8s/roles/traefik/`")
    assert c.form == "path" and c.path == "k8s/roles/traefik/"


def test_symbol_is_clean():
    c = _cite("`scripts/lib/kubectl.py:run` refuses")
    assert c == Citation(
        "symbol", "scripts/lib/kubectl.py:run", "scripts/lib/kubectl.py", "run"
    )


def test_yaml_key_is_clean():
    c = _cite("`k8s/roles/traefik/defaults/main.yml:traefik_replicas` is 2")
    assert c.form == "yaml"
    assert c.path == "k8s/roles/traefik/defaults/main.yml"
    assert c.selector == "traefik_replicas"


def test_yaml_dotted_key_is_clean():
    c = _cite("`hosts/daniel-box/vars.yml:containers_list.0.name`")
    assert c.form == "yaml" and c.selector == "containers_list.0.name"


def test_test_node_is_clean():
    c = _cite(
        "ENFORCED by `scripts/lib/tests/k8s/test_kubectl.py::test_refuses_other_cluster`"
    )
    assert c.form == "test"
    assert c.path == "scripts/lib/tests/k8s/test_kubectl.py"
    assert c.selector == "test_refuses_other_cluster"


def test_marker_is_clean():
    c = _cite(
        "`scripts/deploy_tools/land_lib/land_tags.py:DECIDED: name the changed keys`"
    )
    assert c.form == "marker"
    assert c.selector == "name the changed keys"


def test_a_probe_subcommand_is_no_citation():
    # Nothing runs a probe to hash it, so a probe citation could never grade its section.
    assert parse_citations("`probe.py kuma-drift` answers what is missing") == ([], [])


def test_file_line_is_flagged():
    r = _reject("`deploy_logic.py:458` used to say")
    assert r == Rejected("deploy_logic.py:458", "file:line")


def test_file_line_range_is_flagged():
    assert _reject("`CLAUDE.md:12-20`").reason == "file:line"


def test_bare_word_is_not_a_citation():
    assert parse_citations("run `sops` then `--dry-run` and `kubectl apply`") == (
        [],
        [],
    )


def test_bare_filename_without_slash_is_not_a_citation():
    assert parse_citations("`docker-compose.yml` is rendered") == ([], [])


def test_host_port_is_not_a_citation():
    assert parse_citations("listens on `127.0.0.1:3100`") == ([], [])


def test_fenced_code_is_skipped():
    text = "```\n`scripts/lib/git.py`\n```\nand `scripts/lib/gh.py`"
    cites, _ = parse_citations(text)
    assert [c.raw for c in cites] == ["scripts/lib/gh.py"]


def test_form_census():
    assert FORMS == frozenset({"path", "symbol", "yaml", "test", "marker"})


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


@pytest.mark.parametrize(
    "line",
    [
        "see `scripts/example.sh` for the wrapper",
        "at `k8s/roles/sonarr/tasks/main.yml:12`",
        "the collector listens on `127.0.0.1:4317`",
        "a fixture, `conftest.py::seq`, not a test",
        "a C++ scope `ns::test_helper` is not a file",
        "plain prose with no citation at all",
    ],
)
def test_a_non_node_span_is_flagged_as_no_citation(line):
    assert node_citations(line) == []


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
    "line",
    [
        # A bare path is not a claim about this tree now.
        "see `scripts/deploy.sh` for the wrapper",
        "the `docs/adr/` series",
        "a new role, `k8s/roles/anilist-tags`, runs a CronJob",
        # A pytest node id is not a line reference.
        "pinned by `tests/test_x.py::test_the_thing`",
        # A placeholder segment is a shape, not a path.
        "edit `containers/<svc>/docker-compose.yml:4` instead",
        "run `kubectl get pods` first",
        "plain prose with no code span at all",
        # host:port, not file:line -- the numeric extension trap.
        "the collector listens on `127.0.0.1:4317`",
        "bound to `10.0.0.240:51820` on the LAN",
        "never `0.0.0.0:8080`",
        # An extension the caller's tree does not hold is another repository's file.
        "upstream does it in `deltablock.go:117`",
    ],
)
def test_a_non_line_numbered_span_is_flagged_as_no_citation(line):
    assert line_numbered_citations(line, _EXTENSIONS) == []


@pytest.mark.parametrize(
    "line,expected",
    [
        (
            "run `tests/repo/suite/test_helpers.py` first",
            ["tests/repo/suite/test_helpers.py"],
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


@pytest.mark.parametrize(
    "line",
    [
        "the guards live under `tests/`",
        "see `scripts/deploy.sh` for the wrapper",
        "a role's own `tests/test_macros.py`",
        "tests/repo/suite/test_helpers.py with no code span",
    ],
)
def test_a_non_guard_path_span_is_flagged_as_no_citation(line):
    assert guard_path_citations(line) == []


@pytest.mark.parametrize(
    "line,expected",
    [
        (
            "{% from 'k8s_probes.yml.j2' import http_probe %}",
            ["k8s_probes.yml.j2"],
        ),
        (
            "renders `templates/config/config.yml.j2` and `traefik_labels.yml.j2`",
            ["config/config.yml.j2", "traefik_labels.yml.j2"],
        ),
    ],
)
def test_a_macro_citation_is_clean(line, expected):
    assert macro_citations(line) == expected


@pytest.mark.parametrize(
    "line",
    [
        "the role's `values.yml` and `deployment.yaml.j2`",
        "a plain `docker-compose.yml` file",
        "prose with no template name",
    ],
)
def test_a_non_macro_span_is_flagged_as_no_citation(line):
    assert macro_citations(line) == []


@pytest.mark.parametrize(
    "raw", ["scripts/lib/kubectl.py:run", "scripts/lib/kubectl.py"]
)
def test_every_citation_round_trips_its_raw(raw):
    assert _one(f"`{raw}`").raw == raw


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


def test_a_child_section_holds_only_its_own_text():
    child = sections("CLAUDE.md", _DOC)[2]
    assert child == Section("CLAUDE.md#Alpha child", "Alpha child", "child text\n\n")


def test_a_trailing_atx_closer_is_not_part_of_the_heading():
    got = sections("CLAUDE.md", "## Alpha ##\ntext\n\n## Beta #\n\n## Issue #3\n")
    assert [s.key for s in got] == [
        "CLAUDE.md#Alpha",
        "CLAUDE.md#Beta",
        "CLAUDE.md#Issue #3",
    ]
    assert got[0].heading == "Alpha" and got[0].body == "text\n\n"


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


def _init(tmp_path):
    init_repo(tmp_path)


def test_tracked_files_lists_only_tracked(tmp_path):
    _init(tmp_path)
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "x.txt").write_text("x\n")
    (tmp_path / "a" / "untracked.txt").write_text("y\n")
    git(tmp_path, "add", "a/x.txt")
    assert tracked_files(tmp_path) == frozenset({"a/x.txt"})


def test_in_tree_tracked_file_is_clean(tmp_path):
    _init(tmp_path)
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "x.txt").write_text("x\n")
    git(tmp_path, "add", "a/x.txt")
    tracked = tracked_files(tmp_path)
    assert in_tree(Citation("path", "a/x.txt", "a/x.txt", ""), tracked)


def test_in_tree_directory_with_a_tracked_member_is_clean(tmp_path):
    _init(tmp_path)
    (tmp_path / "a" / "sub").mkdir(parents=True)
    (tmp_path / "a" / "sub" / "y.txt").write_text("y\n")
    git(tmp_path, "add", "a")
    tracked = tracked_files(tmp_path)
    assert in_tree(Citation("path", "a/sub/", "a/sub/", ""), tracked)


def test_in_tree_untracked_file_is_flagged(tmp_path):
    _init(tmp_path)
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "x.txt").write_text("x\n")
    # Never `git add`ed: it exists on disk but not in the index.
    tracked = tracked_files(tmp_path)
    assert not in_tree(Citation("path", "a/x.txt", "a/x.txt", ""), tracked)


def _cited_repo(tmp_path):
    """A repo whose `CLAUDE.md` cites one tracked and one untracked file in one section."""
    _init(tmp_path)
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "x.txt").write_text("x\n")
    (tmp_path / "a" / "untracked.txt").write_text("y\n")
    (tmp_path / "CLAUDE.md").write_text(
        "## Gate\n`a/x.txt` and `a/untracked.txt`.\n\n## Style\nwhy.\n"
    )
    git(tmp_path, "add", "CLAUDE.md", "a/x.txt")
    return tmp_path


def test_repo_citations_keeps_a_tracked_path_citation(tmp_path):
    # Imported here so the old tree fails this test, not the whole module's collection.
    from lib.facts.citations import repo_citations

    by_unit = repo_citations(_cited_repo(tmp_path))
    assert [c.raw for c in by_unit["CLAUDE.md#Gate"]] == ["a/x.txt"]
    assert by_unit["CLAUDE.md#Style"] == []


def test_repo_citations_leaves_out_a_section_with_no_prose(tmp_path):
    """A title, a parent of subheadings, a frontmatter-only preamble and a section holding
    only a generated block bind nothing."""
    from lib.facts.citations import repo_citations

    _init(tmp_path)
    (tmp_path / ".claude" / "rules").mkdir(parents=True)
    (tmp_path / ".claude" / "rules" / "r.md").write_text(
        '---\npaths:\n  - "scripts/**"\n---\n\n# Title\n\n## Parent\n\n### Child\nwhy.\n'
    )
    block = (
        "<!-- generated_from: gen.py -->\n- **Route:** x\n<!-- /generated_from -->\n"
    )
    (tmp_path / "CLAUDE.md").write_text(
        "Opening prose.\n\n## Style\nwhy.\n\n"
        f"## At a glance\n{block}\n## Notable\n{block}\nwhy.\n"
    )
    git(tmp_path, "add", "-A")

    assert sorted(repo_citations(tmp_path)) == [
        ".claude/rules/r.md#Child",
        "CLAUDE.md#",
        "CLAUDE.md#Notable",
        "CLAUDE.md#Style",
    ]


def test_repo_citations_drops_an_untracked_path_citation(tmp_path):
    from lib.facts.citations import repo_citations

    cited = {c.raw for cs in repo_citations(_cited_repo(tmp_path)).values() for c in cs}
    assert "a/untracked.txt" not in cited


def test_in_tree_gitignored_file_is_flagged(tmp_path):
    _init(tmp_path)
    (tmp_path / ".gitignore").write_text("a/ignored.md\n")
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "ignored.md").write_text("spec\n")
    git(tmp_path, "add", ".gitignore")
    tracked = tracked_files(tmp_path)
    assert not in_tree(Citation("path", "a/ignored.md", "a/ignored.md", ""), tracked)


def test_in_tree_out_of_tree_token_is_flagged():
    tracked = frozenset({"k8s/roles/traefik/defaults/main.yml"})
    out_of_tree = [
        Citation("path", "origin/master", "origin/master", ""),
        Citation("path", "10.42.0.0/16", "10.42.0.0/16", ""),
    ]
    assert [c.raw for c in out_of_tree if in_tree(c, tracked)] == []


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


def test_a_history_bullet_keeps_its_nested_bullets_and_ends_at_a_sibling():
    text = (
        f"- {HISTORY_MARKER} gone.**\n\n  - nested `x_y`\n- sibling `a_b`\n"
        "  - its child `c_d`\n"
    )
    assert spans(mask_history(text)) == ["a_b", "c_d"]


def test_the_marker_mid_sentence_is_prose():
    text = f"See the {HISTORY_MARKER} bullet.** `a_b`\n- the {HISTORY_MARKER}** `c_d`\n"
    assert mask_history(text) == text
