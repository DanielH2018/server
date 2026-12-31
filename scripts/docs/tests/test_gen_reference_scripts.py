"""Tests for scripts/docs/reference/scripts.py and the classifier it assembles.

Run: uv run pytest scripts/docs/tests/test_gen_reference_scripts.py
"""

import re
from pathlib import Path

import markdown
import pytest

from docs.reference import scripts as g
from lib import script_classify as sc


def _write(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)


def test_a_script_is_never_imported_to_read_its_docstring(tmp_path):
    """Importing a script runs its module-level code, which may dial a host or take a lock."""
    _write(tmp_path / "boom.py", '"""Summary."""\nraise SystemExit("imported")\n')
    [row] = g.build_rows(tmp_path, repo=tmp_path)
    assert (row["name"], row["summary"]) == ("boom.py", "Summary.")


def test_the_real_scripts_directory_yields_the_known_shape(live_verdicts):
    """Guards the exclusion rules against the live tree, not just fixtures.

    The rows come from `candidates()`, not from the verdicts, so the session's classification
    of the same tree stands in for a second one.
    """
    rows = g.build_rows(verdicts=live_verdicts)
    names = {r["name"] for r in rows}
    assert "probe.py" in names
    assert "land.sh" in names
    assert not any(n.startswith(("test_", "_")) for n in names)
    assert "conftest.py" not in names
    assert len(rows) >= 30


# classify(): how each script is run


@pytest.mark.parametrize(
    ("caller", "text"),
    [
        pytest.param(
            "k8s/roles/r/templates/notes.yml",
            "- name: See `uv run python scripts/lonely.py` for detail\n",
            id="backticks-in-prose",
        ),
        pytest.param(
            ".claude/hooks/h.py",
            'print("the gate (scripts/lonely.py, exit 4) refuses")\n',
            id="sentence-in-a-python-string",
        ),
    ],
)
def test_a_prose_mention_is_not_an_invocation(tmp_path, caller, text):
    scripts = tmp_path / "scripts"
    _write(scripts / "lonely.py", '"""Summary."""\n')
    _write(tmp_path / caller, text)
    assert sc.classify(tmp_path, scripts)["lonely.py"][0] == "adhoc"


@pytest.mark.parametrize(
    ("caller", "text", "kind"),
    [
        pytest.param(
            "hosts/components/c/templates/x.service.j2",
            "ExecStart=/usr/bin/flock /run/x \\\n  /srv/scripts/tool.sh\n",
            "scheduled",
            id="template-unit-with-a-continued-exec-line",
        ),
        pytest.param(
            "hosts/components/c/templates/x@.service.j2",
            "ExecStart=/srv/scripts/tool.sh %i\n",
            "gate",
            id="unit-started-on-demand",
        ),
        pytest.param(
            "hosts/components/c/files/run.py",
            'ARGV = ["python", "scripts/tool.sh"]\n',
            "gate",
            id="component-program",
        ),
        pytest.param(
            "hosts/components/c/templates/w.sh.j2",
            "launcher={{ clone_dir }}/scripts/tool.sh\n",
            "gate",
            id="assigned-path",
        ),
        pytest.param(
            "hosts/components/c/component.yml",
            "files:\n  - {shared: tool.sh, dst: /x}\nenable:\n  x.timer: {}\n",
            "scheduled",
            id="shipped-by-a-component-with-a-timer",
        ),
        pytest.param(
            "k8s/roles/r/files/x.py",
            'SAMPLE = "scripts/gone/tool.sh"\n',
            "adhoc",
            id="path-that-is-no-file",
        ),
    ],
)
def test_what_reaches_a_script(tmp_path, caller, text, kind):
    scripts = tmp_path / "scripts"
    _write(scripts / "tool.sh", "# Summary.\n")
    _write(tmp_path / caller, text)
    assert sc.classify(tmp_path, scripts)["tool.sh"][0] == kind


def test_the_live_tree_classifies_the_names_we_already_know(live_verdicts):
    """A derivation that quietly narrows reads exactly like one that works.

    Every name here has an invocation site someone can open. If one moves to `adhoc`,
    either the tree changed or the census stopped seeing a whole class of caller.
    """
    verdicts = live_verdicts
    expected = {
        "build_docs.py": "scheduled",
        "secret_rotation.py": "scheduled",
        "render_templates.py": "gate",
        "validate_ha_config.py": "gate",
        "grafana_dashboard_uids.py": "gate",
        "probe.py": "gate",
        "docs_provenance.py": "library",
        "core.py": "library",
        "etcd_restore_drill.sh": "scheduled",  # shipped under another name, on a timer
    }
    assert {name: verdicts[name][0] for name in expected} == expected


def test_every_reference_generator_is_reached_from_the_docs_cron(live_verdicts):
    """build_docs.py runs them, docs-refresh.sh runs build_docs.py, a cron runs that."""
    verdicts = live_verdicts
    generators = [p.name for p in (g.SCRIPTS / "docs" / "reference").glob("*.py")]
    assert len(generators) >= 5
    assert all(verdicts[name][0] == "scheduled" for name in generators)


def _basename_clashes(paths):
    """Pairs of paths sharing a basename, in the order given."""
    seen: dict[str, Path] = {}
    clashes = []
    for path in paths:
        if path.name in seen:
            clashes.append(f"{seen[path.name]} and {path}")
        seen[path.name] = path
    return clashes


def test_no_two_scripts_share_a_basename():
    """The page keys verdicts and importers on a script's bare filename.

    Two files with the same basename in different `scripts/` subdirectories therefore
    merge into one row, and the merged row states things that are false: it lists one
    area's importers against the other area's module.

    Keying by path would relocate the ambiguity rather than remove it. The evidence that
    a script is invoked comes from free text — a cron `job:` string, an argv literal, a
    shell line — and that text often names a bare filename with no directory at all. A
    path-keyed generator still needs a basename-to-path resolution step, and that step is
    undecidable for exactly the colliding names this test forbids. So uniqueness is the
    invariant, and this is where it is enforced. Sibling, different invariant, keep apart:
    the `no-two-import-roots-share-a-module-basename` row of
    `tests/repo/census_rows/test_census_rows_python.py` forbids one NAME at two
    import roots (`pythonpath`, role `files/`, test-inserted `scripts/<dir>`) — sys.path
    shadowing, so every root but top level only.
    """
    clashes = _basename_clashes(sc.candidates(g.SCRIPTS))
    assert not clashes, (
        "two scripts share a basename, so they merge into one row on the reference page: "
        + "; ".join(clashes)
    )


def test_the_basename_guard_flags_a_real_clash():
    clashes = _basename_clashes(
        [
            Path("scripts/backup/common.py"),
            Path("scripts/docs/common.py"),
            Path("scripts/docs/render.py"),
        ]
    )
    assert clashes == ["scripts/backup/common.py and scripts/docs/common.py"]


def test_every_exit_code_link_lands_on_a_heading_of_the_page(live_verdicts):
    page = g.render_markdown(g.build_rows(verdicts=live_verdicts))
    html = markdown.markdown(page, extensions=["tables", "toc"])

    links = set(re.findall(r'href="#([^"]+)"', html))
    assert "scriptsdeploy_toolslandsh" in links
    assert links - set(re.findall(r'<h\d id="([^"]+)"', html)) == set()


def test_an_imported_module_is_counted_and_gets_no_row(tmp_path):
    _write(tmp_path / "tool.py", '"""Run me."""\n')
    _write(tmp_path / "helper.py", '"""Import me."""\n')
    verdicts = {"helper.py": ("library", "imported by tool.py")}
    page = g.render_markdown(g.build_rows(tmp_path, tmp_path.parent, verdicts))
    assert "tool.py` |" in page
    assert "helper.py" not in page
    assert "1 module(s) that are only imported are left out." in page
