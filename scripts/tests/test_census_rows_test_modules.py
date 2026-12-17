"""Censuses of the pytest-only modules: the git and subprocess shared-helper rules, one row each.

A test module does not re-derive what a shared helper already decides: its scratch git
repository (`lib.git_testing`), or its fake binaries, `PATH` and deadline (`lib.proc_testing`).
The Jinja environment, repo root and shell-template rules are the same shape, in
`test_census_rows_test_renders.py`.
The detectors are in `_test_module_rules.py`; a row's `reason` keeps what its file's
docstring said a reader needs before changing the rule.

Every row in both files reads one census, `pytest_only_modules()`: each tracked module
`is_pytest_only` accepts under a `testpaths` root. The three files each had their own walk; this is the render-and-path file's,
the widest of them. It drops none of the other two's modules. It adds `evals/tests/` and
`scripts/conftest.py` to the git rules, and `scripts/conftest.py`, `tests/leakguard.py`
and home-assistant's `jinja_harness.py` to the proc_testing rules.

Run: uv run pytest scripts/tests/test_census_rows_test_modules.py
"""

import re
import tomllib

import pytest
from _inventory_read_rules import inventory_reads
from _row_table import (
    Census,
    Subject,
    check,
    lines_matching,
    proof_problems,
    share,
    tracked,
)
from _test_module_rules import (
    GIT_SCRUB,
    MODULE_FLOOR,
    handbuilt_path_prefixes,
    handwritten_executables,
    pytest_only_modules,
    raw_git_calls,
    unbounded_launches,
)

from lib.repo_paths import REPO

SELF = "scripts/tests/test_census_rows_test_modules.py"
PLAN_CITATION = re.compile(
    r"target-architecture"
    r"|(?<![\w-])(?:[dhmrg]\d-[a-z0-9-]+|contracts|design|alertmanager-ui-and-readers)\.md\b"
)
DERANDOMIZE = re.compile(r"\bderandomize\s*=")

ROWS = (
    Census(
        name="tests-run-no-git-write-through-subprocess",
        reason=(
            "`lib.git_testing` exists because twenty-five test modules each re-derived the same "
            "`GIT_*` scrub and disagreed on what went in it. A module that forgets one line "
            "passes on a workstation and writes the primary repository under `prek`'s pytest "
            "hook, where `git commit` exports `GIT_DIR` and `GIT_INDEX_FILE`. A read verb "
            "against the real checkout (`git ls-files`) is harmless; a write verb goes through "
            "`lib.git_testing.git`. Read from the AST, so a docstring is prose."
        ),
        files=pytest_only_modules,
        offence=lambda s: raw_git_calls(s.text),
        red=(
            Subject("a.py", 'subprocess.run(["git", "init"], cwd=p)'),
            Subject("b.py", 'subprocess.run(("git", "commit"), cwd=p)'),
            Subject("c.py", 'subprocess.check_output(["git", "worktree", "add", p])'),
        ),
        green=(
            Subject("a.py", 'from lib.git_testing import git\ngit(repo, "status")\n'),
            Subject("b.py", 'subprocess.run(["git", "ls-files", "-z"], cwd=REPO)'),
            Subject("c.py", 'subprocess.run(["git", "rev-parse", "HEAD"])'),
            Subject("d.py", 'subprocess.run(("git", "worktree", "list"))'),
            Subject("e.py", 'subprocess.run(["bash", str(script)], cwd=p)'),
            Subject("f.py", "subprocess.run([sys.executable, str(tool)])"),
            Subject(
                "g.py", 'subprocess.CompletedProcess(args=["git", "x"], returncode=0)'
            ),
            Subject("h.py", '"""A raw subprocess.run(["git", ...]) here wrote it."""'),
        ),
        min_matches=MODULE_FLOOR,
        must_find=frozenset(
            {
                "tests/repo/ci_workflows/test_ci_empty_pr_merge_fails.py",
                ".claude/hooks/tests/instructions/test_rules_globs_match_a_tracked_file.py",
                "scripts/deploy_tools/tests/land/test_land_tools.py",
                "scripts/lib/tests/k8s/test_render_guard.py",
            }
        ),
    ),
    Census(
        name="tests-take-the-git-scrub-from-git-testing",
        reason=(
            "The other half of the git rule: a test module does not re-derive the `GIT_*` "
            "scrub as its own comprehension. Import `scrubbed_env` from `lib.git_testing`."
        ),
        files=pytest_only_modules,
        offence=lines_matching(GIT_SCRUB),
        red=(
            Subject(
                "a.py",
                'env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}',
            ),
            Subject(
                "b.py", "for v in [n for n in os.environ if n.startswith('GIT_')]:"
            ),
        ),
        green=(Subject("a.py", "from lib.git_testing import scrubbed_env\n"),),
        min_matches=MODULE_FLOOR,
        allow={
            SELF: "the red fixtures above hold the offending spelling as text",
            "scripts/lib/tests/git_and_gh/test_git_testing.py": "the module under test IS the scrub",
        },
    ),
    Census(
        name="tests-write-fake-binaries-through-proc-testing",
        reason=(
            "`lib.proc_testing` exists because every test driving a shell script re-decided "
            "the launch flags, the `PATH` prefix and the exec bit (#3056). A writer that "
            "forgets the exec bit fails as `Permission denied` from inside the script under "
            "test, which reads as a bug in the script. The shape is a `.chmod(<exec bit>)` on "
            "a path the same function wrote; a chmod alone is a permission fixture. Use "
            "`fake_bin(directory, name=body)` or `write_exec(path, body)`."
        ),
        files=pytest_only_modules,
        offence=lambda s: handwritten_executables(s.text),
        red=(
            Subject(
                "a.py",
                "def f(p):\n    s = p / 'git'\n    s.write_text('#!/bin/sh\\n')\n"
                "    s.chmod(0o755)\n",
            ),
            Subject(
                "b.py",
                "def f(p):\n    (p / 'git').write_text('x')\n    (p / 'git').chmod(0o700)\n",
            ),
            # The loop spelling: the directory the write and the chmod share pairs them.
            Subject(
                "c.py",
                "def f(p):\n    (p / 'git').write_text('x')\n"
                "    for n in ('git',):\n        (p / n).chmod(0o755)\n",
            ),
        ),
        green=(
            Subject(
                "a.py",
                "def f(p):\n    (root / 'hold').write_text('x')\n    root.chmod(0o755)\n",
            ),
            Subject("b.py", "def f(p):\n    p.parent.chmod(0o500)\n"),
            Subject("c.py", "def f(p):\n    p.write_text('x')\n    p.chmod(0o000)\n"),
            Subject("d.py", '"""s.write_text(t); s.chmod(0o755) used to be here."""\n'),
            Subject(
                "e.py",
                "from lib.proc_testing import fake_bin\n"
                "def f(tmp_path):\n    fake_bin(tmp_path / 'bin', git='echo x\\n')\n",
            ),
        ),
        min_matches=MODULE_FLOOR,
        must_find=frozenset(
            {
                ".claude/hooks/tests/conftest.py",
                "hosts/tests/repo_crons/test_github_ruleset_drift.py",
                "tests/staging/_fence_probe.py",
                "scripts/deploy_tools/tests/land_merge/test_land_detach.py",
                "scripts/validate/tests/repo_checks/test_vale_sync_guard.py",
            }
        ),
        allow={
            "scripts/dev/tests/repo_tools/test_gen_hook_settings.py": (
                "the exec bit IS the subject: `hook_files` must read a hook committed WITHOUT "
                "it, so the fixture writes one file with the bit and one without"
            ),
            "tests/leakguard.py": (
                "the pytest plugin that installs the session-wide recording shims before the "
                "first test runs; it is the layer `lib.proc_testing`'s stubs are prepended over"
            ),
        },
    ),
    Census(
        name="tests-build-no-path-prefix-by-hand",
        reason=(
            "The `PATH` half of the proc_testing rule. A hit is a string putting something in "
            "front of an existing `PATH` value, in an `env=` dict or `monkeypatch.setenv`. "
            "Pass the directory as `run(..., stub_bin=...)`, or use `path_with(directory, "
            "env=...)`. A pinned value such as `/usr/bin:/bin` is the subject's environment."
        ),
        files=pytest_only_modules,
        offence=lambda s: handbuilt_path_prefixes(s.text),
        red=(
            Subject(
                "a.py", "env = {'PATH': f\"{d}{os.pathsep}{os.environ['PATH']}\"}\n"
            ),
            Subject("b.py", "env['PATH'] = str(d) + ':' + env['PATH']\n"),
            Subject(
                "c.py", "monkeypatch.setenv('PATH', f\"{d}:{os.environ['PATH']}\")\n"
            ),
        ),
        green=(
            Subject("a.py", "env = {'PATH': '/usr/bin:/bin'}\n"),
            Subject("b.py", "env = {'PATH': f'{d}:/usr/bin'}\n"),
            Subject("c.py", "return run(['bash', 's.sh'], stub_bin=stubs)\n"),
        ),
        min_matches=MODULE_FLOOR,
    ),
    Census(
        name="tests-launch-no-subprocess-without-a-deadline",
        reason=(
            "A child with no deadline that wedges parks the whole CI run instead of failing "
            "its own test. Call `lib.proc_testing.run`, which supplies `DEFAULT_TIMEOUT`, or "
            "pass `timeout=` with the reason at the line, `timeout=None` included where "
            "outliving every deadline is the point. That spelling is why this row has no "
            "`allow`: an exemption would cover a module's other launches too. "
            "`from subprocess import run` is a hit because it rebinds the bare `run` name. "
            "`Popen` is not covered; `_test_module_rules.py` records why at the marker after "
            "`_BOUNDABLE_LAUNCHES`."
        ),
        files=pytest_only_modules,
        offence=lambda s: unbounded_launches(s.text),
        red=(
            Subject("a.py", "subprocess.run(['x'], check=True)\n"),
            Subject("b.py", "subprocess.check_output(['x'])\n"),
            Subject("c.py", "sp.call(['x'])\n"),
            Subject("d.py", "import subprocess\nfrom subprocess import run\n"),
        ),
        green=(
            Subject("a.py", "subprocess.run(['x'], timeout=5)\n"),
            Subject("b.py", "subprocess.run(['x'], **kw)\n"),
            Subject("c.py", "subprocess.Popen(['x'])\n"),
            Subject("d.py", "run(['x'])\nclient.run(['x'])\n"),
            Subject("e.py", '"""subprocess.run([x]) used to be here."""\n'),
        ),
        min_matches=MODULE_FLOOR,
        must_find=frozenset(
            {
                ".claude/hooks/tests/hook_contract/test_hook_scripts_executable.py",
                "tests/_helpers.py",
                "tests/repo/suite/test_testpaths_covers_every_test_file.py",
                "scripts/deploy_tools/tests/land/test_land_tools.py",
                "scripts/lib/tests/git_and_gh/test_git.py",
            }
        ),
    ),
    Census(
        name="tests-cite-no-target-architecture-plan",
        reason=(
            "The finished slice plans are history, archived under `docs/archive/`, so a test "
            "that reads one, or a docstring that sends the reader to one, breaks or goes stale "
            "when a plan moves (#8179). Anchor the fact to the ADR under `docs/adr/` that "
            "records it, writing it there first if no ADR does. A slice-plan file name "
            "(`d5-bulk-move.md`, `contracts.md`, `design.md`) is a hit without its directory too."
        ),
        files=pytest_only_modules,
        offence=lines_matching(PLAN_CITATION),
        red=(
            Subject("a.py", 'PLAN = REPO / "docs" / "target-architecture" / "x.md"\n'),
            Subject(
                "b.py", '"""The plan is docs/target-architecture/deploy/d5.md."""\n'
            ),
            Subject("c.py", "# d5-bulk-move.md, *Reaching Prometheus*\n"),
            Subject("d.py", "msg = 'must name a commit (contracts.md C6)'\n"),
            Subject("e.py", "# is design.md's trigger to cut reconcile\n"),
            Subject("f.py", "# alertmanager-ui-and-readers.md, *Readers*\n"),
            Subject(
                "g.py", '"""deploy/d7-superseding-promotions.md has the design."""\n'
            ),
        ),
        green=(
            Subject(
                "a.py", '"""docs/adr/0020-flux-applies-the-cluster.md records it."""\n'
            ),
            Subject("b.py", "# The architecture of the target render.\n"),
            Subject("c.py", 'DOC = REPO / "docs" / "adr" / "index.md"\n'),
            Subject("d.py", '"""See docs/python-design.md."""\n'),
        ),
        min_matches=MODULE_FLOOR,
        must_find=frozenset(
            {"hosts/lib/tests/package_builder/test_host_package_builder_refusals.py"}
        ),
        allow={
            SELF: "the row's own pattern and subjects name the directory",
            "tests/repo/_archived_plan_citations_row.py": (
                "the shipped-files row that refuses a stub citation names the directory in "
                "its pattern and subjects; it reads no plan"
            ),
            "tests/services/alert_rules/test_alert_runbook_urls.py": (
                "its `CITED_PAGE` pattern excludes a design-doc citation from the runbook "
                "rule, and its fixture is an alert description; it reads no plan"
            ),
        },
    ),
    Census(
        name="inventory-files-are-read-through-lib-estate",
        reason=(
            "ADR-0042 moves the inventory's files, so a module that opens one by path reads "
            "nothing after the move. Read a value through `lib.estate.shared_vars()` or "
            "`host_vars(host)`, or an `Estate`. A hit is a call that takes an inventory path "
            "as its receiver or an argument, or a function whose parameter defaults to one; "
            "`relative_to`, `copytree`, `copy_host_files` and `host_vars_file` only name the path. Every Python file is in the "
            "census, not only the tests."
        ),
        files=lambda: tracked("*.py"),
        offence=lambda s: inventory_reads(s.text, REPO / s.rel),
        red=(
            Subject(
                "a.py",
                "from lib.repo_paths import ESTATE_VARS\nload_yaml(ESTATE_VARS)\n",
            ),
            Subject(
                "g.py",
                "from lib.repo_paths import K8S_VARS, HOSTS_SHARED_VARS\n"
                "load_yaml(K8S_VARS)\nHOSTS_SHARED_VARS.read_text()\n",
            ),
            Subject(
                "b.py",
                "from lib.repo_paths import HOST_VARS\n"
                'vars_of(HOST_VARS / "daniel-pi" / "vars.yml")\n',
            ),
            Subject(
                "c.py",
                "from lib.repo_paths import REPO\n"
                'GROUP = REPO / "estate" / "vars.yml"\n'
                "GROUP.read_text()\n",
            ),
            Subject(
                "d.py",
                "from lib.repo_paths import HOST_VARS\n"
                "def names(host_vars=HOST_VARS):\n    pass\n",
            ),
            Subject(
                "f.py",
                "from lib.repo_paths import HOST_VARS\n"
                "def f(host_vars: dict):\n    pass\n"
                'HOST_VARS.glob("*")\n',
            ),
            Subject(
                "e.py", 'from lib.repo_paths import HOST_VARS\nHOST_VARS.glob("*")\n'
            ),
        ),
        green=(
            Subject("a.py", "from lib.estate import shared_vars\nshared_vars()\n"),
            Subject(
                "b.py",
                "from lib.repo_paths import HOST_VARS, REPO\n"
                "HOST_VARS.relative_to(REPO)\n"
                'shutil.copytree(HOST_VARS, tmp / "host_vars")\n',
            ),
            Subject(
                "c.py",
                "from lib.estate import Inventory\n"
                "def render(template: str, host_vars: dict):\n"
                "    return render_text(template, host_vars)\n",
            ),
        ),
        min_matches=2000,
        must_find=frozenset({"scripts/lib/estate.py"}),
        allow={
            **dict.fromkeys(
                ("scripts/lib/render_guard.py", "scripts/lib/inventory_lists.py"),
                "`lib.estate` reads the files through it",
            ),
            **dict.fromkeys(
                (
                    "hosts/lib/tests/bootstrap/test_bootstrap_host_pins.py",
                    "hosts/tests/k3s/test_etcd_metrics_single_switch.py",
                    "hosts/tests/host_config/test_unattended_origins_pattern.py",
                    "tests/deploy/test_renovate_automerge_follows_the_autodeploy_denylist.py",
                ),
                "it reads the file's text or asserts which file declares a key, which "
                "ADR-0042 step 6 decides per key",
            ),
        },
    ),
    Census(
        name="property-tests-take-their-settings-from-the-profile",
        reason=(
            "`tests/hypothesis_profiles.py` owns the seed policy: `ci` replays fixed inputs "
            "and the nightly sweep's `sweep` profile draws fresh ones. A test module that "
            "sets `derandomize=` itself pins its inputs under the sweep too, so the one run "
            "meant to explore never explores it. Drop the argument and let the profile decide."
        ),
        files=pytest_only_modules,
        offence=lines_matching(DERANDOMIZE),
        red=(
            Subject("a.py", "FIXED = settings(derandomize=True, database=None)\n"),
            Subject("b.py", "@settings(max_examples=50, derandomize = True)\n"),
        ),
        green=(
            Subject("a.py", "@settings(max_examples=50)\n"),
            Subject("b.py", '"""The ci profile derandomizes every property test."""\n'),
        ),
        min_matches=MODULE_FLOOR,
        allow={
            SELF: "the red fixtures above hold the offending spelling as text",
            "tests/hypothesis_profiles.py": "the module that owns the profiles",
        },
    ),
)

ROWS = share(ROWS)


_IDS = [row.name for row in ROWS]


@pytest.mark.parametrize("row", ROWS, ids=_IDS)
def test_census_row_holds_on_the_tree(row: Census):
    problems = check(row)
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("row", ROWS, ids=_IDS)
def test_census_row_flags_its_red_subjects_and_passes_its_green_ones(row: Census):
    assert not proof_problems(row)


def test_the_census_hook_gate_matches_every_module_the_census_reads():
    """These rows run in their own prek hook, gated on the census.

    A module the census judges that the gate misses can change alone and skip both files.
    """
    hooks = tomllib.loads((REPO / "prek.toml").read_text())["repos"]
    gate = next(
        hook["files"]
        for repo in hooks
        for hook in repo.get("hooks", [])
        if hook.get("id") == "static-ratchet-tests-test-modules"
    )
    census = pytest_only_modules()
    assert "tests/k8s/_manifest_guards.py" in census
    assert "hosts/lib/tests/host_lib/test_checkout_sync.py" in census
    assert [path for path in census if not re.search(gate, path)] == []
