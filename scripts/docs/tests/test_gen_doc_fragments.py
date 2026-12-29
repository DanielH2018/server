"""Tests for the doc fragments: their readers, their renderers, and the two-way wiring.

`fragment_readers` finds the sources, `fragment_renderers` is pure, and `gen_doc_fragments`
wires every fragment both ways -- a page includes it, and it exists for the page to include.
Each test reaches the module that owns the function, so a name that moves fails here rather
than resolving through a re-export.
"""

import re
from pathlib import Path

from docs import fragment_renderers as renderers
from docs import gen_doc_fragments as g
from secrets_mgmt.rotation_tools import load_registry
from secrets_mgmt.secrets_lib.secret_registry import record_names

DOCS = g.REPO / "docs"
INCLUDE = re.compile(
    r'^--8<-- "assets/generated/fragments/([\w-]+)\.md"$', re.MULTILINE
)


def _includes() -> dict[str, list[Path]]:
    """fragment name -> the pages that include it. Walks every page the site build would render."""
    found: dict[str, list[Path]] = {}
    for page in DOCS.rglob("*.md"):
        if "assets/generated" in page.as_posix():
            continue
        for name in INCLUDE.findall(page.read_text()):
            found.setdefault(name, []).append(page)
    return found


# Wiring: both directions


def test_every_include_names_a_fragment_this_script_emits():
    unknown = {n: p for n, p in _includes().items() if n not in g.FRAGMENTS}
    assert not unknown, f"includes with no generator: {unknown}"


def test_every_fragment_is_included_by_at_least_one_page():
    dead = sorted(set(g.FRAGMENTS) - set(_includes()))
    assert not dead, (
        f"generated but never included, so nothing would notice it rotting: {dead}"
    )


def test_every_committed_fragment_matches_what_the_generator_writes_now(tmp_path):
    """The cron regenerates these; a committed fragment that differs is a hand edit."""
    g.write_fragments(tmp_path)
    committed = g.REPO / g.DEFAULT_OUT_DIR
    for name in g.FRAGMENTS:
        assert (tmp_path / f"{name}.md").read_text() == (
            committed / f"{name}.md"
        ).read_text(), f"{name}.md is stale or hand-edited: run {g.SELF}"


def test_the_header_carries_the_provenance_marker_the_hook_reads():
    # block-protected-edits.py exempts a .md under docs/assets/generated that LACKS
    # `generated_from:`, so a fragment without it would be silently hand-editable.
    assert "generated_from:" in g.header(["x"])
    assert g.header(["x"]).startswith("<!--")


def test_every_record_key_has_a_mechanism_bullet_and_no_other_key_does():
    page = (DOCS / "deploy" / "secret-rotation.md").read_text()
    section = page.split("### Record keys", 1)[1].split("\n## ", 1)[0]
    bullets = re.findall(r"^- `(\w+)` —", section, re.MULTILINE)
    assert bullets == record_names(load_registry(g.SECRET_REGISTRY))


# Renderers: pure, and they can go red

_DEFAULTS = {
    "k3s_longhorn_r2_volumes": ["homelab/a", "homelab/b"],
    "k3s_longhorn_weekly_volumes": ["homelab/c"],
    "k3s_longhorn_nobackup_volumes": [],
    "k3s_longhorn_weekly_backup_minute_hour": "30 4",
    "k3s_longhorn_backup_armed": False,
    "k3s_longhorn_backup_cron": "30 3 * * *",
    "k3s_longhorn_backup_retain": 14,
    "k3s_longhorn_weekly_backup_retain": 2,
    "k3s_longhorn_daily_backup_budget": 16,
}


def test_longhorn_tiers_renders_the_defaults_it_is_given():
    out = renderers.render_longhorn_tiers(_DEFAULTS)
    assert "| Daily | R2 (`r2`) | 2 | `30 3 * * *` | 14 |" in out
    assert "| 1, one weekday each | `30 4 * * <declared shard>` | 2 |" in out
    assert "`homelab/a`, `homelab/b`" in out


def test_longhorn_tiers_says_when_backups_are_disarmed():
    assert "**disarmed**" in renderers.render_longhorn_tiers(_DEFAULTS)
    assert "are armed" in renderers.render_longhorn_tiers(
        {**_DEFAULTS, "k3s_longhorn_backup_armed": True}
    )


def test_fix_exits_1_once_then_0(tmp_path):
    """The prek hook stops the commit on the 1, and the re-run must let it through."""
    argv = ["--fix", "--out-dir", str(tmp_path)]
    assert [g.main(argv), g.main(argv)] == [1, 0]
