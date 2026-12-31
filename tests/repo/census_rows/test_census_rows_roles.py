"""Censuses of the role tree's tasks, templates and defaults, one `_row_table.Census` row each.

Each row replaces a test file of its own. A row's `reason` keeps what that file's
docstring said a reader needs before changing the rule. The ship rows read a role's
`templates/` as literal text on purpose: their subject is the basename a task or template
names, which a render does not change.

Run: uv run pytest tests/repo/census_rows/test_census_rows_roles.py
"""

import ast
import re

import pytest

from lib.repo_paths import BUILDER_FILE, BUILDER_LIB
from _config_file_rows import CONFIG_FILE_ROWS
from _cross_role_files_row import BUILDERS_READ_ANOTHER_ROLES_FILE_ON_PURPOSE
from _defaults_and_inventory_rows import DEFAULTS_AND_INVENTORY_ROWS
from _flux_ownership_row import K8S_ROLES_ARE_REACHABLE
from _host_script_row import HOST_SCRIPT_WRITES
from _manifest_template_row import (
    NO_ROLE_FILE_NAMES_A_MISSING_TEMPLATE,
    NO_ROLE_SHIPS_A_MANIFEST_TEMPLATE,
)
from _role_files_rows import (
    DASHBOARDS_IN_EXPORTER_FORM,
    NO_DASHBOARD_QUERY_IS_SWITCHED_OFF,
    ROLE_PYTHON_HAS_TESTS,
)
from _row_table import Census, Subject, check, proof_problems, tracked
from _secrets_config_rows import SECRETS_CONFIG_ROWS
from _services_comments_row import NO_DESCRIBED_SERVICES
from _shipped_python_row import BUILDERS_SHIP_PYTHON_BY_ITS_IMPORTS
from _verify_scripts_row import VERIFY_SCRIPTS_USE_FLUX_JOB_VERIFY
from _template_macro_rows import TEMPLATE_MACRO_ROWS
from _builder_shape_rows import BUILDER_SHAPE_ROWS


def _role_files(*directories: str) -> list[str]:
    """Every tracked file under `k8s/roles/<role>/<directory>/`, and each role's builder.

    A builder names the files it embeds as a template does, so it is read with them.
    """
    return [
        rel
        for rel in tracked("k8s/roles/*")
        if (len(parts := rel.split("/")) > 4 and parts[3] in directories)
        or parts[3:] == [BUILDER_FILE]
        or (len(parts) == 5 and parts[3] == BUILDER_LIB)
    ]


def _code(subject: Subject) -> list[tuple[int, str]]:
    """(line number, text before any `#`) for each line. A comment naming a file is not a ship."""
    return [
        (n, line.split("#", 1)[0])
        for n, line in enumerate(subject.text.splitlines(), 1)
    ]


# Jinja `{# #}` comments name test files freely, so a `.py` on any other line is not a ship.
_PY_SHIP_LINE = re.compile(r"""\brole_(?:file|scripts)\(""")
_PY_BASENAME = re.compile(r"(?<![\w.-])([\w-][\w.-]*\.py)\b")


def _shipped_py(subject: Subject) -> list[tuple[int, str]]:
    """(line, basename) for every `.py` file `subject` names on a line that ships a file."""
    return [
        (n, name)
        for n, code in _code(subject)
        if _PY_SHIP_LINE.search(code)
        for name in _PY_BASENAME.findall(code)
    ]


# Blind spot: a ship naming no basename, such as a directory or a name built from a variable,
# would pass this row and map to no deploy tag in `role_paths.role_for`.
SHIPPED_MD = re.compile(
    r"""role_file\(\s*(?:ctx\s*,\s*)?['"][^'"]*?(?P<d>[\w.-]+\.md)"""
    r"""|^\s*-\s+['"]?(?P<c>[\w.-]+\.md)['"]?\s*$"""
)


def _shipped(pattern: re.Pattern[str], subject: Subject) -> list[tuple[int, str]]:
    """(line, basename) for every file `subject` names as one to put on a host."""
    return [
        (n, name)
        for n, code in _code(subject)
        for match in pattern.finditer(code)
        if (name := next(g for g in match.groups() if g))
    ]


_DOTTED_DATA_JSONPATH = re.compile(r"jsonpath=['\"]?\{\.data\.[^}]*\\\.")

_FENCE_WITHOUT_A_MARKER = """
def valheim(ctx: Context) -> Manifest:
    return policy("valheim", [])
"""
_FENCE_WITH_A_MARKER = """
def valheim(ctx: Context) -> Manifest:
    # DECIDED: valheim opens two UDP ports to every source.
    return policy("valheim", [])
"""


def _bespoke_policies(text: str) -> list[tuple[str, str]]:
    """(name, source) of each `def name(ctx) -> Manifest` in a netpol-baseline builder file.

    The homelab baseline is the one such function that is no per-workload fence.
    """
    tree = ast.parse(text)
    return [
        (node.name, ast.get_source_segment(text, node) or "")
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and [a.arg for a in node.args.args] == ["ctx"]
        and isinstance(node.returns, ast.Name)
        and node.returns.id == "Manifest"
        and node.name != "homelab_baseline"
    ]


def _bespoke_policies_without_a_decision(subject: Subject) -> list[str]:
    return [
        f"{name} opens with no DECIDED: marker"
        for name, source in _bespoke_policies(subject.text)
        if "# DECIDED: " not in source
    ]


def _tests_directories(rel: str) -> list[str]:
    above = rel.split("/")[4:-1]
    return [f"{rel} is in a `tests` directory"] if "tests" in above else []


ROWS = (
    Census(
        name="no-role-ships-a-pytest-file",
        reason=(
            "`role_paths.is_test_path` drops test-suite paths before `land.sh` maps a change to "
            "a deploy tag, and `path_kinds.is_test_only_path` before it decides whether the "
            "change moves the bundle, so a change to a role's own `tests/` or to a "
            "`test_*.py`/`conftest.py` gates no workload. That is safe only while a file they "
            "drop is also one no ConfigMap receives. Rename the shipped file, or narrow those "
            "predicates."
        ),
        files=lambda: _role_files("templates"),
        offence=lambda s: [
            f"line {n} ships {name}"
            for n, name in _shipped_py(s)
            if name == "conftest.py" or name.startswith("test_")
        ],
        count=lambda s: len(_shipped_py(s)),
        red=(
            Subject("b.yml", "data: \"{{ role_file('files/conftest.py') }}\"\n"),
            Subject("builder.py", 'x = role_file(ctx, "files/test_app.py")\n'),
            Subject("builder.py", 'x = role_scripts(ctx, "files/test_app.py")\n'),
        ),
        green=(
            Subject("builder.py", 'x = role_file(ctx, "files/deploy_logic.py")\n'),
            Subject("b.yml", "# role_file('test_commented.py') is not a ship\n"),
            Subject("c.yml", "{# test_render.py pins this block #}\n"),
        ),
        min_matches=14,
        # Two ConfigMap-inlined scripts.
        must_find=frozenset(
            {
                "k8s/roles/longhorn-reconcile/builder.py",
                "k8s/roles/failed-pod-reaper/builder.py",
            }
        ),
    ),
    Census(
        name="no-role-keeps-a-tests-directory-under-files",
        reason=(
            "`role_paths.is_test_path` drops every path with a `tests` directory in it, so "
            "`land.sh` reports nothing to deploy for a change there, and an image or a ConfigMap "
            "that takes a folder of `files/` whole ships it all the same. Name the directory "
            "for what it holds, such as `checks/`."
        ),
        files=lambda: _role_files("files"),
        offence=lambda s: _tests_directories(s.rel),
        count=lambda s: 1,
        red=(Subject("k8s/roles/a/files/dbt/tests/shares.sql", ""),),
        green=(
            Subject("k8s/roles/a/files/dbt/checks/shares.sql", ""),
            Subject("k8s/roles/a/files/tests.py", ""),
        ),
        min_matches=100,
        must_find=frozenset(
            {"k8s/roles/airflow/files/dbt/checks/assert_usage_shares_are_fractions.sql"}
        ),
    ),
    Census(
        name="no-role-ships-a-markdown-file",
        reason=(
            "`role_paths.role_for` maps every `.md` to no role, so `land.sh` gates no deploy tag "
            "for it, `land_tags.doc_paths` reads it as a change nothing renders, and "
            "`cluster_pins` lets a pin-bump PR carry it as docs. That is safe only while a `.md` "
            "they skip is also one no ConfigMap receives. Rename the shipped file, or give "
            "role_for a carve-out; this scan matches a literal basename and the comment above "
            "SHIPPED_MD names the glob shapes it cannot see."
        ),
        # `defaults/` and `vars/` too: a list of basenames there ships files.
        files=lambda: _role_files("templates", "defaults", "vars"),
        offence=lambda s: [
            f"line {n} ships {name}" for n, name in _shipped(SHIPPED_MD, s)
        ],
        red=(
            Subject("b.yml", "example_config_files:\n  - listed.md\n"),
            Subject(
                "c.yml",
                "example_modules:\n  - name: README.md\n"
                "    src: \"{{ role_file('files/README.md', role='other') }}\"\n",
            ),
            Subject("builder.py", 'x = role_file(ctx, "files/RUNBOOK.md")\n'),
        ),
        green=(
            Subject("a.yml", "# role_file('files/COMMENTED.md') is not a ship\n"),
            Subject(
                "c.yml",
                "example_modules:\n  - name: run.py\n"
                "    src: \"{{ role_file('files/run.py') }}\"\n",
            ),
            Subject("b.yml", "example_config_files:\n  - settings.yaml\n"),
        ),
        min_matches=224,
        # The `*_files` lists the bare-entry alternative exists for.
        must_find=frozenset({"k8s/roles/home-assistant/defaults/main.yml"}),
    ),
    Census(
        name="bespoke-netpol-says-why-it-is-not-a-callers-fence",
        reason=(
            "A per-workload NetworkPolicy of one TCP port admitting same-namespace `app:` "
            "callers belongs on its containers_list entry as `netpol_from`/`netpol_fences`, "
            "where the callers builder renders it (`edge.networkpolicy`). That builder stays at "
            "this one shape rather than growing to absorb another. Every hand-written one in "
            "netpol-baseline's builder files is of another shape, and a `# DECIDED:` comment in "
            "its function says which (#3701). A new one either moves onto the entry or carries "
            "that marker, so the next census does not have to re-derive it."
        ),
        # The callers loop is the model itself, and the homelab baseline is not a per-workload fence.
        files=lambda: tracked(
            "k8s/roles/netpol-baseline/builder.py",
            "k8s/roles/netpol-baseline/builder_lib/*.py",
        ),
        offence=_bespoke_policies_without_a_decision,
        count=lambda s: len(_bespoke_policies(s.text)),
        red=(Subject("builder.py", _FENCE_WITHOUT_A_MARKER),),
        green=(Subject("builder.py", _FENCE_WITH_A_MARKER),),
        min_matches=13,
        must_find=frozenset({"k8s/roles/netpol-baseline/builder.py"}),
    ),
    Census(
        name="ha-config-reads-no-persistent-notification-state",
        reason=(
            "Home Assistant has kept persistent notifications out of the state machine since "
            "release 2023.6, so `states.persistent_notification` is always empty and a template "
            "that counts it is always false. The arrival flush counted it and delivered no held "
            "alert for five months (#9598). Keep what a template must read back in an entity, "
            "as `sensor.bedroom_held_alerts` does."
        ),
        files=lambda: tracked("k8s/roles/home-assistant/files/*"),
        offence=lambda s: [
            f"line {n} reads states.persistent_notification"
            for n, code in _code(s)
            if "states.persistent_notification" in code
        ],
        red=(
            Subject(
                "alerts.yaml",
                '      value_template: "{{ states.persistent_notification | list | count > 0 }}"\n',
            ),
        ),
        green=(
            Subject(
                "alerts.yaml",
                "      value_template: \"{{ state_attr('sensor.bedroom_held_alerts', 'held') | count > 0 }}\"\n"
                "    - service: persistent_notification.dismiss\n",
            ),
        ),
        must_find=frozenset({"k8s/roles/home-assistant/files/automations/alerts.yaml"}),
    ),
    Census(
        name="no-script-reads-a-dotted-secret-key-by-jsonpath",
        reason=(
            "`kubectl get secret -o jsonpath={.data.users_database\\.yml}` does not error on a "
            "key whose name contains a dot: it prints nothing and exits 0. Authelia's read-back "
            "guard used that form, so it saw no existing hash on every run, regenerated the "
            "argon2 hash with a fresh salt, rewrote the Secret and rolled the pod. Fetch "
            "{.data} and index the map instead, where a missing key is visible."
        ),
        files=lambda: tracked(
            "k8s/roles/*/templates/*",
            "k8s/roles/*/files/*",
            "hosts/components/*/templates/*",
            "hosts/components/*/files/*",
        ),
        offence=lambda s: [
            f"line {n} reads a dotted .data key through jsonpath"
            for n, code in _code(s)
            if _DOTTED_DATA_JSONPATH.search(code)
        ],
        red=(
            Subject(
                "a.sh",
                "kubectl get secret x -o jsonpath='{.data.users_database\\.yml}'\n",
            ),
        ),
        green=(
            Subject("a.sh", "kubectl get svc x -o jsonpath='{.spec.clusterIP}'\n"),
            Subject("b.sh", "# kubectl get secret x -o jsonpath='{.data.a\\.b}'\n"),
        ),
        min_matches=500,
        must_find=frozenset(
            {"k8s/roles/longhorn-restore-drill/templates/longhorn-restore-drill.sh.j2"}
        ),
    ),
    HOST_SCRIPT_WRITES,
    K8S_ROLES_ARE_REACHABLE,
    ROLE_PYTHON_HAS_TESTS,
    DASHBOARDS_IN_EXPORTER_FORM,
    NO_DASHBOARD_QUERY_IS_SWITCHED_OFF,
    *CONFIG_FILE_ROWS,
    *SECRETS_CONFIG_ROWS,
    *DEFAULTS_AND_INVENTORY_ROWS,
    *TEMPLATE_MACRO_ROWS,
    *BUILDER_SHAPE_ROWS,
    BUILDERS_READ_ANOTHER_ROLES_FILE_ON_PURPOSE,
    BUILDERS_SHIP_PYTHON_BY_ITS_IMPORTS,
    NO_ROLE_SHIPS_A_MANIFEST_TEMPLATE,
    NO_ROLE_FILE_NAMES_A_MISSING_TEMPLATE,
    NO_DESCRIBED_SERVICES,
    VERIFY_SCRIPTS_USE_FLUX_JOB_VERIFY,
)

_IDS = [row.name for row in ROWS]


@pytest.mark.parametrize("row", ROWS, ids=_IDS)
def test_census_row_holds_on_the_tree(row: Census):
    problems = check(row)
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("row", ROWS, ids=_IDS)
def test_census_row_flags_its_red_subjects_and_passes_its_green_ones(row: Census):
    assert not proof_problems(row)
