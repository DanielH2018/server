"""Every k8s role carries a CLAUDE.md, which a session reads before touching the role.

Run: uv run pytest tests/repo/docs/test_role_claude_md.py
"""

from pathlib import Path

from _helpers import K8S_ROLES
from _role_census import role_dirs

# `manifests` is a member, not an exclusion: the shared render role needs a doc.
FLOOR = 60
MEMBERS = frozenset({"pihole", "traefik", "flux"})


# DECIDED: role-doc size has no CI gate, by the operator's ruling, because the inject hook
# delivers a doc over its budget as its head plus an outline of the sections it cut.
# `.claude/hooks/inject-nested-docs.py --report` prints each doc's margin.
def _undocumented(roles_dir: Path) -> list[str]:
    return [
        d.name
        for d in role_dirs(roles_dir, skip_dotted=True)
        if not (d / "CLAUDE.md").is_file()
    ]


def test_census_finds_its_named_members() -> None:
    found = {d.name for d in role_dirs(K8S_ROLES, skip_dotted=True)}
    assert len(found) >= FLOOR, f"only found {len(found)} roles under {K8S_ROLES}"
    assert MEMBERS <= found, f"missing from the census: {MEMBERS - found}"


def test_every_role_has_a_claude_md() -> None:
    assert not _undocumented(K8S_ROLES)


def test_fixture_role_with_no_doc_is_flagged(tmp_path: Path) -> None:
    for name in ("widget", "gadget"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "main.yml").touch()
    (tmp_path / "gadget" / "CLAUDE.md").write_text("# gadget\n")
    assert _undocumented(tmp_path) == ["widget"]
