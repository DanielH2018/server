"""Tests for scripts/docs/reference/scripts.py and the classifier it assembles.

Fixture-driven: a synthetic scripts/ directory under tmp_path.
Run: uv run pytest scripts/docs/tests/test_gen_reference_scripts.py
"""

import textwrap
from pathlib import Path

from docs.reference import scripts as g
from lib import script_classify as sc


def _write(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(body))


def _build(scripts):
    """`build_rows` over a synthetic tree, classified against that tree alone.

    These tests read the summary, usage and tests columns. Classifying against the real repo
    read every cron, hook and workflow in it once per test, for verdicts none of them checks.
    """
    return g.build_rows(scripts, repo=scripts)


def test_a_script_is_never_imported_to_read_its_docstring(tmp_path):
    """Importing runs module-level code; ast.parse does not.

    A generator that imported its subjects would run 40 scripts' worth of top-level code
    on every docs refresh — including anything that dials a host or takes a lock.
    """
    _write(tmp_path / "boom.py", '"""Summary."""\nraise SystemExit("imported")\n')
    rows = {r["name"]: r for r in _build(tmp_path)}
    assert rows["boom.py"]["summary"] == "Summary."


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


def _repo(tmp_path):
    """A synthetic tree with one of every place a script can be invoked from."""
    scripts = tmp_path / "scripts"
    for name in ("cronned", "wrapped", "gated", "shipped", "lib", "lonely"):
        _write(scripts / f"{name}.py", '"""Summary."""\n')
    _write(scripts / "user.py", '"""Summary."""\nimport lib\n')

    _write(tmp_path / "prek.toml", 'entry = "uv run python scripts/gated.py"\n')
    _write(
        tmp_path / ".github" / "workflows" / "ci.yml",
        "jobs:\n  x:\n    steps:\n      - run: python scripts/shipped.py\n",
    )
    units = tmp_path / "hosts" / "components" / "c" / "units"
    _write(
        units / "homelab-nightly.service",
        "[Service]\nExecStart=uv run python scripts/cronned.py\n",
    )
    _write(
        units / "homelab-wrapped.service",
        "[Service]\nExecStart=/usr/lib/homelab/wrap\n",
    )
    _write(
        tmp_path / "hosts" / "components" / "c" / "templates" / "wrap.sh.j2",
        "#!/bin/sh\nuv run python scripts/wrapped.py\n",
    )
    return tmp_path, scripts


def test_a_prose_mention_is_not_an_invocation(tmp_path):
    """Every CLAUDE.md and half the role defaults cite these scripts in backticks."""
    repo, scripts = _repo(tmp_path)
    _write(
        tmp_path / "k8s" / "roles" / "r" / "templates" / "notes.yml",
        "- name: See `uv run python scripts/lonely.py` for detail\n",
    )
    assert sc.classify(repo, scripts)["lonely.py"][0] == "adhoc"


def test_a_sentence_in_a_python_string_is_not_an_invocation(tmp_path):
    """session-health.py prints "(scripts/deploy_tools/deploy_lib/staleness.py, exit 4)" as prose."""
    repo, scripts = _repo(tmp_path)
    _write(
        tmp_path / ".claude" / "hooks" / "h.py",
        'print("the gate (scripts/lonely.py, exit 4) refuses")\n',
    )
    assert sc.classify(repo, scripts)["lonely.py"][0] == "adhoc"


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
        # 'scheduled' outranks 'gate' in _PRECEDENCE; the Loki route witness's timer invokes
        # `probe.py loki-labels`.
        "probe.py": "scheduled",
        "docs_provenance.py": "library",
        "core.py": "library",
        "etcd_restore_drill.sh": "adhoc",  # a package ships it, and its cron names a full path
    }
    assert {name: verdicts[name][0] for name in expected} == expected


def test_every_reference_generator_is_reached_from_the_docs_cron(live_verdicts):
    """build_docs.py runs them, docs-refresh.sh runs build_docs.py, a cron runs that.

    The generators are found by DIRECTORY, not by a `gen_reference_` filename prefix. They
    carried that prefix until they moved into `scripts/docs/reference/`, at which point the
    prefix match returned an empty list — the `>= 5` below is what said so, since a vacuous
    `all()` over nothing passes.
    """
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
    """The RED half of the pair above.

    The clean half runs against a tree that currently satisfies the invariant, so on its
    own it is indistinguishable from a check that never fires.
    """
    clashes = _basename_clashes(
        [
            Path("scripts/backup/common.py"),
            Path("scripts/docs/common.py"),
            Path("scripts/docs/render.py"),
        ]
    )
    assert clashes == ["scripts/backup/common.py and scripts/docs/common.py"]
