import json
import os

import pytest
import yaml
from _k8s_render import render_role_template

from vault_notes import NoteNotFound, Vault, WriteRefused, exclude_paths_from_env

NOTES = {
    "Projects/Alpha.md": (
        "---\ntags: [project/alpha]\nstatus: active\n---\n"
        "Alpha brews tea in the kettle. See [[Beta]], [[Secret]] and [Gamma](../Reference/Gamma.md).\n"
        "#inbox\n"
    ),
    "Projects/Beta.md": "Beta mentions the kettle twice: kettle. Back to [[Alpha|the alpha note]].\n",
    "Reference/Gamma.md": "Gamma is reference material about teapots.\n",
    "94 Docs/Visible.md": "A visible kettle note beside the hidden folder. [[Alpha]]\n",
    "94 Docs/superpowers-x/Kept.md": "A kettle note in a sibling folder. [[Alpha]]\n",
}
HIDDEN = {
    ".obsidian/workspace.md": "kettle [[Alpha]]\n",
    "Projects/.trash/Old.md": "kettle [[Alpha]]\n",
    "Projects/.draft.md": "kettle [[Alpha]]\n",
    "94 Docs/superpowers/Secret.md": "kettle [[Alpha]]\n",
    "94 Docs/superpowers/deep/Deeper.md": "kettle [[Alpha]]\n",
}
EXCLUDE = ["94 Docs/superpowers/"]


@pytest.fixture
def vault(tmp_path):
    root = tmp_path / "vault"
    for i, (rel, text) in enumerate({**NOTES, **HIDDEN}.items()):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        os.utime(path, (1_700_000_000 + i, 1_700_000_000 + i))
    return Vault(root, EXCLUDE)


def test_search_finds_notes_holding_every_term_best_match_first(vault):
    hits = vault.search("kettle")
    assert [h["path"] for h in hits][:1] == ["Projects/Beta.md"]
    assert {h["path"] for h in hits} == {
        "Projects/Alpha.md",
        "Projects/Beta.md",
        "94 Docs/Visible.md",
        "94 Docs/superpowers-x/Kept.md",
    }
    assert [h["path"] for h in vault.search("kettle tea")] == ["Projects/Alpha.md"]
    assert "kettle" in hits[0]["snippet"]


def test_search_filters_by_tag_and_by_folder(vault):
    assert [h["path"] for h in vault.search(tag="project")] == ["Projects/Alpha.md"]
    assert [h["path"] for h in vault.search(tag="#inbox")] == ["Projects/Alpha.md"]
    assert [h["path"] for h in vault.search("kettle", path="Projects")] == [
        "Projects/Beta.md",
        "Projects/Alpha.md",
    ]


def test_search_returns_no_hidden_note(vault):
    paths = {h["path"] for h in vault.search("kettle", limit=100)}
    assert not paths & HIDDEN.keys()


def test_read_note_returns_body_frontmatter_tags_and_resolved_links(vault):
    note = vault.read_note("Projects/Alpha")
    assert note["frontmatter"] == {"tags": ["project/alpha"], "status": "active"}
    assert note["body"].startswith("Alpha brews tea")
    assert note["tags"] == ["inbox", "project/alpha"]
    assert note["links"] == [
        {"target": "Beta", "path": "Projects/Beta.md"},
        {"target": "Secret", "path": None},
        {"target": "../Reference/Gamma.md", "path": "Reference/Gamma.md"},
    ]


@pytest.mark.parametrize("path", [*HIDDEN, "../outside.md"])
def test_read_note_refuses_a_hidden_or_escaping_path(vault, path):
    with pytest.raises(NoteNotFound):
        vault.read_note(path)


def test_read_note_refuses_a_symlink_into_a_hidden_folder(vault):
    link = vault.root / "Projects" / "Alias.md"
    link.symlink_to(vault.root / "94 Docs" / "superpowers" / "Secret.md")
    with pytest.raises(NoteNotFound):
        vault.read_note("Projects/Alias.md")


def test_read_note_refuses_a_symlink_out_of_the_vault(tmp_path):
    (tmp_path / "outside.md").write_text("kettle outside the vault\n")
    (tmp_path / "vault" / "Projects").mkdir(parents=True)
    (tmp_path / "vault" / "Projects" / "Out.md").symlink_to(tmp_path / "outside.md")
    with pytest.raises(NoteNotFound):
        Vault(tmp_path / "vault").read_note("Projects/Out.md")


def test_no_walk_returns_a_symlinked_note_or_its_text(vault):
    target = vault.root / "94 Docs" / "superpowers" / "Plan.md"
    target.write_text("zephyr [[Alpha]]\n")
    (vault.root / "Projects" / "Alias.md").symlink_to(target)
    assert vault.search("zephyr") == []
    assert "Projects/Alias.md" not in {n["path"] for n in vault.recent_notes(100)}
    assert "Projects/Alias.md" not in {
        b["path"] for b in vault.backlinks("Projects/Alpha.md")
    }


def test_list_folder_lists_visible_entries_folders_first(vault):
    assert vault.list_folder() == [
        {"name": "94 Docs", "path": "94 Docs", "type": "folder"},
        {"name": "Projects", "path": "Projects", "type": "folder"},
        {"name": "Reference", "path": "Reference", "type": "folder"},
    ]
    assert [e["path"] for e in vault.list_folder("94 Docs")] == [
        "94 Docs/superpowers-x",
        "94 Docs/Visible.md",
    ]


@pytest.mark.parametrize(
    "folder", [".obsidian", "Projects/.trash", "94 Docs/superpowers"]
)
def test_list_folder_refuses_a_hidden_folder(vault, folder):
    with pytest.raises(NoteNotFound):
        vault.list_folder(folder)


def test_recent_notes_lists_visible_notes_newest_first(vault):
    assert [n["path"] for n in vault.recent_notes(limit=100)] == list(reversed(NOTES))


def test_backlinks_names_only_visible_linking_notes(vault):
    assert [b["path"] for b in vault.backlinks("Projects/Alpha.md")] == [
        "94 Docs/Visible.md",
        "94 Docs/superpowers-x/Kept.md",
        "Projects/Beta.md",
    ]


@pytest.mark.parametrize(
    "entry", ["94 Docs/superpowers", "94 docs/SUPERPOWERS/", "94 Docs//superpowers"]
)
def test_an_exclude_path_matches_by_segment_whatever_its_spelling(tmp_path, entry):
    (tmp_path / "94 Docs" / "superpowers").mkdir(parents=True)
    (tmp_path / "94 Docs" / "superpowers" / "Secret.md").write_text("kettle")
    vault = Vault(tmp_path, [entry])
    assert vault.search("kettle") == []


def test_an_exclude_path_matches_whatever_its_unicode_normal_form(tmp_path):
    (tmp_path / "Café").mkdir()
    (tmp_path / "Café" / "Menu.md").write_text("kettle")
    vault = Vault(tmp_path, ["Café/"])
    assert vault.search("kettle") == []


@pytest.mark.parametrize("entry", ["./94 Docs/superpowers", "94 Docs/../Projects"])
def test_an_exclude_path_with_a_dot_segment_is_refused(tmp_path, entry):
    with pytest.raises(ValueError, match="segment"):
        Vault(tmp_path, [entry])


def test_an_unset_exclude_list_refuses_to_start():
    with pytest.raises(SystemExit, match="VAULT_MCP_EXCLUDE_PATHS is unset"):
        exclude_paths_from_env({})


def test_an_empty_exclude_list_is_allowed_with_a_warning(caplog):
    assert exclude_paths_from_env({"VAULT_MCP_EXCLUDE_PATHS": ""}) == []
    assert "VAULT_MCP_EXCLUDE_PATHS is empty" in caplog.text


def test_a_note_removed_mid_walk_is_skipped(vault, monkeypatch):
    real_walk = os.walk

    def walk_with_a_vanished_note(top):
        for dirpath, dirnames, filenames in real_walk(top):
            yield dirpath, dirnames, [*filenames, "Vanished.md"]

    monkeypatch.setattr(os, "walk", walk_with_a_vanished_note)
    assert [h["path"] for h in vault.search("brews")] == ["Projects/Alpha.md"]


@pytest.mark.parametrize(
    "call",
    [
        lambda v: v.read_note("Projects/Al\0pha"),
        lambda v: v.list_folder("Proj\0ects"),
        lambda v: v.search(path="Proj\0ects"),
    ],
)
def test_a_path_with_a_nul_byte_is_not_found(vault, call):
    with pytest.raises(NoteNotFound):
        call(vault)


def test_the_rendered_exclude_list_hides_the_operators_folder(vault):
    pod = yaml.safe_load(render_role_template("vault-mcp", "deployment.yaml"))["spec"][
        "template"
    ]
    (server,) = [c for c in pod["spec"]["containers"] if c["name"] == "vault-mcp"]
    env = {e["name"]: e.get("value") for e in server["env"]}
    rendered = Vault(vault.root, exclude_paths_from_env(env))
    assert {h["path"] for h in rendered.search("kettle", path="94 Docs")} == {
        "94 Docs/Visible.md",
        "94 Docs/superpowers-x/Kept.md",
    }
    with pytest.raises(NoteNotFound):
        rendered.read_note("94 Docs/superpowers/Secret.md")


def test_the_server_mounts_the_vault_writable(vault):
    pod = yaml.safe_load(render_role_template("vault-mcp", "deployment.yaml"))["spec"][
        "template"
    ]
    (server,) = [c for c in pod["spec"]["containers"] if c["name"] == "vault-mcp"]
    (mount,) = [m for m in server["volumeMounts"] if m["mountPath"] == "/vault"]
    assert not mount.get("readOnly", False)


def test_create_note_writes_a_new_note_and_its_folders(vault):
    assert vault.create_note("Inbox/Today/Idea", "A new idea.") == {
        "path": "Inbox/Today/Idea.md"
    }
    assert (vault.root / "Inbox/Today/Idea.md").read_text() == "A new idea.\n"
    assert vault.read_note("Inbox/Today/Idea")["body"] == "A new idea.\n"


def test_create_note_refuses_to_overwrite_a_note(vault):
    before = (vault.root / "Projects/Beta.md").read_text()
    with pytest.raises(WriteRefused, match="already exists"):
        vault.create_note("Projects/Beta.md", "replaced")
    assert (vault.root / "Projects/Beta.md").read_text() == before


@pytest.mark.parametrize(
    "path",
    [
        ".obsidian/New.md",
        "Projects/.trash/New.md",
        "94 Docs/superpowers/New.md",
        "94 docs/SUPERPOWERS/deep/New.md",
        "../outside.md",
        "Projects/New\0.md",
    ],
)
def test_create_note_refuses_a_hidden_or_escaping_path(vault, path):
    with pytest.raises(NoteNotFound):
        vault.create_note(path, "text")
    assert not (vault.root.parent / "outside.md").exists()


def test_create_note_refuses_a_path_through_a_symlinked_folder(tmp_path):
    (tmp_path / "outside").mkdir()
    (tmp_path / "vault").mkdir()
    (tmp_path / "vault" / "Out").symlink_to(tmp_path / "outside")
    with pytest.raises(WriteRefused, match="symlink"):
        Vault(tmp_path / "vault").create_note("Out/New.md", "text")
    assert list((tmp_path / "outside").iterdir()) == []


@pytest.mark.parametrize("path", ["projects/New.md", "Projects/beta.md"])
def test_create_note_refuses_a_name_that_differs_from_an_entry_only_by_case(
    vault, path
):
    with pytest.raises(WriteRefused, match="only by case"):
        vault.create_note(path, "text")
    assert not (vault.root / "projects").exists()


@pytest.mark.parametrize("name", ["a:b", "a|b", "a#b", "a[b]", "a?b"])
def test_create_note_refuses_a_name_obsidian_refuses(vault, name):
    with pytest.raises(WriteRefused, match="character"):
        vault.create_note(f"Projects/{name}.md", "text")


def test_create_note_writes_under_an_existing_folder_whose_name_it_would_refuse(vault):
    (vault.root / "C#").mkdir()
    assert vault.create_note("C#/New", "text") == {"path": "C#/New.md"}


def test_append_to_note_adds_text_on_a_new_line_and_keeps_the_rest(vault):
    note = vault.root / "Reference/Gamma.md"
    note.write_text("Gamma has no final newline")
    assert vault.append_to_note("Reference/Gamma", "- appended") == {
        "path": "Reference/Gamma.md"
    }
    vault.append_to_note("Reference/Gamma.md", "- again\n")
    assert note.read_text() == "Gamma has no final newline\n- appended\n- again\n"


@pytest.mark.parametrize("path", [*HIDDEN, "Projects/Missing.md", "../outside.md"])
def test_append_to_note_refuses_a_missing_hidden_or_escaping_note(vault, path):
    (vault.root.parent / "outside.md").write_text("outside\n")
    with pytest.raises(NoteNotFound):
        vault.append_to_note(path, "text")
    assert (vault.root.parent / "outside.md").read_text() == "outside\n"
    if path in HIDDEN:
        assert (vault.root / path).read_text() == HIDDEN[path]


def test_append_to_note_refuses_empty_text(vault):
    with pytest.raises(WriteRefused):
        vault.append_to_note("Projects/Beta.md", "")


SECTIONED = (
    "---\n# Plan\nstatus: draft\n---\n"
    "# Plan\nIntro.\n\n"
    "## Tasks\n- old task\n\n### Sub\nnested\n\n"
    "## Notes\n```\n## Tasks\n```\nkept\n"
)


def test_replace_section_rewrites_one_section_and_keeps_the_rest(tmp_path):
    vault = _vault_of(tmp_path, {"Plan.md": SECTIONED})
    result = vault.replace_section("Plan", "Tasks", "- new task")
    assert result["heading"] == "## Tasks"
    assert result["previous"] == "- old task\n\n### Sub\nnested\n\n"
    assert (tmp_path / "Plan.md").read_text() == SECTIONED.replace(
        "- old task\n\n### Sub\nnested\n\n", "- new task\n\n"
    )


def test_replace_section_takes_the_heading_with_its_level_marks(tmp_path):
    vault = _vault_of(tmp_path, {"Plan.md": "﻿" + SECTIONED})
    vault.replace_section("Plan.md", "# Plan", "New intro.")
    assert (
        (tmp_path / "Plan.md")
        .read_text()
        .startswith("﻿---\n# Plan\nstatus: draft\n---\n# Plan\nNew intro.\n")
    )
    with pytest.raises(WriteRefused, match="no heading"):
        vault.replace_section("Plan.md", "### Tasks", "x")


def test_replace_section_writes_under_a_heading_on_the_last_line(tmp_path):
    vault = _vault_of(tmp_path, {"Log.md": "Intro\n## Today"})
    assert vault.replace_section("Log", "Today", "done")["previous"] == ""
    assert (tmp_path / "Log.md").read_text() == "Intro\n## Today\ndone\n"


@pytest.mark.parametrize(
    "text, error",
    [
        ("## A\nx\n## A\ny\n", "2 headings"),
        (b"# A\n\xff\n", "not UTF-8"),
    ],
)
def test_replace_section_refuses_an_ambiguous_heading_or_a_note_it_cannot_decode(
    tmp_path, text, error
):
    note = tmp_path / "N.md"
    note.write_bytes(text if isinstance(text, bytes) else text.encode())
    before = note.read_bytes()
    with pytest.raises(WriteRefused, match=error):
        Vault(tmp_path).replace_section("N.md", "A", "new")
    assert note.read_bytes() == before


@pytest.mark.parametrize(
    "path", ["94 Docs/superpowers/Secret.md", "Projects/Missing.md", "../outside.md"]
)
def test_replace_section_refuses_a_missing_hidden_or_escaping_note(vault, path):
    (vault.root.parent / "outside.md").write_text("# A\nx\n")
    with pytest.raises(NoteNotFound):
        vault.replace_section(path, "A", "new")
    assert (vault.root.parent / "outside.md").read_text() == "# A\nx\n"


def test_move_note_relinks_every_note_that_linked_to_it(vault):
    (vault.root / "Reference/Gamma.md").write_text(
        "See [part](../Projects/Alpha.md#Tea) and [[Alpha#Tea|tea]].\n"
    )
    result = vault.move_note("Projects/Alpha", "Archive/2026/Alpha Old")
    assert result == {
        "path": "Archive/2026/Alpha Old.md",
        "previous_path": "Projects/Alpha.md",
        "relinked": [
            "94 Docs/Visible.md",
            "94 Docs/superpowers-x/Kept.md",
            "Archive/2026/Alpha Old.md",
            "Projects/Beta.md",
            "Reference/Gamma.md",
        ],
    }
    assert not (vault.root / "Projects/Alpha.md").exists()
    assert (
        "[[Alpha Old|the alpha note]]" in (vault.root / "Projects/Beta.md").read_text()
    )
    assert (vault.root / "Reference/Gamma.md").read_text() == (
        "See [part](../Archive/2026/Alpha%20Old.md#Tea) and [[Alpha Old#Tea|tea]].\n"
    )
    moved = (vault.root / "Archive/2026/Alpha Old.md").read_text()
    assert "[Gamma](../../Reference/Gamma.md)" in moved
    assert "[[Beta]]" in moved
    for rel, text in HIDDEN.items():
        assert (vault.root / rel).read_text() == text


def test_move_note_relinks_a_link_the_new_name_would_capture(tmp_path):
    vault = _vault_of(
        tmp_path,
        {
            "A/Note.md": '---\nup: "[[Other]]"\n---\n[[Target]]\n```\n[[Other]]\n```\n',
            "B/Target.md": "target\n",
            "C/Other.md": "other\n",
        },
    )
    assert vault.move_note("C/Other.md", "A/Target.md")["relinked"] == ["A/Note.md"]
    assert (tmp_path / "A/Note.md").read_text() == (
        '---\nup: "[[Other]]"\n---\n[[B/Target]]\n```\n[[Other]]\n```\n'
    )


def test_a_table_link_with_an_escaped_pipe_is_a_backlink_and_is_relinked(tmp_path):
    vault = _vault_of(
        tmp_path,
        {
            "Plan.md": "plan\n",
            "Table.md": "| Doc |\n| --- |\n| [[Plan\\|the plan]] |\n",
        },
    )
    assert [b["path"] for b in vault.backlinks("Plan.md")] == ["Table.md"]
    assert vault.move_note("Plan.md", "Old Plan.md")["relinked"] == ["Table.md"]
    assert (tmp_path / "Table.md").read_text() == (
        "| Doc |\n| --- |\n| [[Old Plan\\|the plan]] |\n"
    )


def test_move_note_refuses_to_overwrite_a_note(vault):
    before = (vault.root / "Projects/Alpha.md").read_text()
    with pytest.raises(WriteRefused, match="already exists"):
        vault.move_note("Projects/Alpha.md", "Projects/Beta.md")
    assert (vault.root / "Projects/Alpha.md").read_text() == before
    assert "[[Alpha|" in (vault.root / "Projects/Beta.md").read_text()


def test_move_note_refuses_a_source_through_a_symlinked_folder(tmp_path):
    vault = _vault_of(tmp_path, {"Real/N.md": "n\n"})
    (tmp_path / "Link").symlink_to(tmp_path / "Real")
    with pytest.raises(WriteRefused, match="symlink"):
        vault.move_note("Link/N.md", "Moved.md")
    assert (tmp_path / "Real/N.md").exists()


@pytest.mark.parametrize(
    "path", ["94 Docs/superpowers/Secret.md", "Projects/Missing.md"]
)
def test_move_note_refuses_a_missing_or_hidden_note(vault, path):
    with pytest.raises(NoteNotFound):
        vault.move_note(path, "Inbox/Moved.md")
    assert not (vault.root / "Inbox").exists()


def _vault_of(root, notes):
    for rel, text in notes.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())
    return Vault(root)


def test_frontmatter_tags_are_read_from_a_note_with_a_bom(tmp_path):
    vault = _vault_of(tmp_path, {"Note.md": "\ufeff---\ntags: [found]\n---\nBody.\n"})
    assert [h["path"] for h in vault.search(tag="found")] == ["Note.md"]
    assert vault.read_note("Note")["body"].startswith("Body.")


def test_a_four_dash_line_does_not_close_frontmatter(tmp_path):
    vault = _vault_of(tmp_path, {"Note.md": "---\nstatus: draft\n----\nText\n"})
    assert vault.read_note("Note")["frontmatter"] == {}


def test_frontmatter_with_an_alias_reads_as_empty(tmp_path):
    anchors = "a0: &a0 [x, x]\n" + "".join(
        f"a{i}: &a{i} [*a{i - 1}, *a{i - 1}]\n" for i in range(1, 4)
    )
    vault = _vault_of(tmp_path, {"Note.md": f"---\n{anchors}---\nBody.\n"})
    note = vault.read_note("Note")
    assert note["frontmatter"] == {}
    json.dumps(note)


def test_a_folder_link_resolves_vault_absolute_or_by_shortest_suffix(tmp_path):
    vault = _vault_of(
        tmp_path,
        {
            "A/Sub/Note.md": "",
            "Deep/er/Sub/Note.md": "",
            "Sub/Root.md": "",
            "A/Sub/Root.md": "",
            "B/Linker.md": "[[Sub/Note]] [[Sub/Root]]",
            "C/Absolute.md": "[[/Deep/er/Sub/Note]]",
        },
    )
    assert vault.read_note("B/Linker")["links"] == [
        {"target": "Sub/Note", "path": "A/Sub/Note.md"},
        {"target": "Sub/Root", "path": "Sub/Root.md"},
    ]
    assert [b["path"] for b in vault.backlinks("A/Sub/Note.md")] == ["B/Linker.md"]
    assert [b["path"] for b in vault.backlinks("Deep/er/Sub/Note.md")] == [
        "C/Absolute.md"
    ]


def test_a_snippet_shows_the_match_after_text_casefold_lengthens(tmp_path):
    vault = _vault_of(tmp_path, {"Note.md": "ß" * 300 + " kettle"})
    (hit,) = vault.search("kettle")
    assert "kettle" in hit["snippet"]
