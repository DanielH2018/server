"""Textual censuses of the tracked docs, templates, workflows and paths, one row each.

Each row replaces a test file of its own. A row's `reason` keeps what that file's
docstring said a reader needs before changing the rule. The harness supplies the
`subject gone` failure, the floor, the named members, the stale-allow check and the red/green
proof (`tests/_row_table.py`). Python-source rows are in `test_census_rows_python.py`.

Run: uv run pytest tests/repo/census_rows/test_census_rows_text.py
"""

import re

import pytest
from _config_rows import CONFIG_ROWS
from _host_logging_rows import HOST_SCRIPTS_LOG_TO_THEIR_UNITS_STREAM
from _shimmed_path_row import PREPENDED_PATHS, RESET_PATHS, SHIMMED_PATHS
from _test_script_bodies_row import TEST_SCRIPT_BODIES
from _check_schedule_row import A_CHECKS_SCHEDULE_LIVES_IN_ITS_ENTRY
from _component_contract_row import COMPONENT_TIMERS_CARRY_A_CONTRACT
from _agent_tools_key_row import AGENTS_LIMIT_TOOLS_WITH_THE_TOOLS_KEY
from _comment_provenance_rows import (
    COMMENTS_CARRY_NO_DATE,
    COMMENTS_CITE_NO_TICKET,
    COMMENTS_DRAW_NO_RULER,
)
from _etcd_snapshot_flags_row import ETCD_SNAPSHOT_LONG_FLAGS
from _runbook_exec_arguments_row import RUNBOOK_EXEC_ARGUMENTS_ARE_LITERAL
from _runbook_k3s_sudo_row import RUNBOOK_K3S_COMMANDS_CARRY_SUDO
from _runbook_kubectl_sudo_row import KUBECTL_WRITES_RUN_AS_ADMIN
from _sshd_signin_journal_row import DOCS_SEARCH_AUTH_LOG_FOR_SIGN_INS
from _runbook_rows import (
    BREAK_GLASS_LISTS_EVERY_SCENARIO,
    RUNBOOKS_UNMASK_WHAT_THEY_MASK,
)
from _group_vars_host_reader_row import HOST_KEYS_IN_GROUP_VARS_HAVE_A_READER
from _instruction_ticket_row import INSTRUCTIONS_CITE_NO_PROVENANCE_TICKET
from _prek_files_paths_row import PREK_FILES_PATHS_RESOLVE
from _role_python_paths_row import ROLE_FILES_CITE_REAL_PYTHON_PATHS
from _unit_kubeconfig_row import UNITS_REACHING_THE_CLUSTER_SET_KUBECONFIG
from _unit_prefix_row import DOCS_NAME_UNITS_AS_THEY_SHIP
from _vocabulary_row import VOCABULARY_COPIES_IMPORT_THEIR_OWNER
from _old_pi_name_row import THE_PI_IS_NAMED_DANIEL_PI0
from _read_only_skill_writes_row import READ_ONLY_REVIEW_SKILLS_WRITE_NO_TRACKED_FILE
from _review_ledger_glob_row import REVIEW_SKILLS_LIST_LEDGERS_FROM_ANY_USERS_STORE
from _archived_plan_citations_row import NO_FILE_CITES_A_DELETED_PLAN
from _manifest_yaml_row import RENDERER_LIB_WRITES_YAML_THROUGH_MANIFEST_YAML
from _ansible_mention_row import LIVE_DOCS_NAME_NO_ANSIBLE
from _docs_mentions_row import DOCS_MENTIONS_RESOLVE
from _boot_network_oneshot_row import BOOT_NETWORK_ONESHOTS_RETRY
from _byte_rate_unit_row import BYTE_RATE_PANELS_CARRY_A_BYTE_RATE_UNIT
from _claude_service_name_row import CLAUDE_READERS_MATCH_THE_DESKTOP_APP
from deploy_tools.land_lib import policy
from _host_package_units import host_package_units as _host_package_units
from _row_table import (
    Census,
    Subject,
    check,
    lines_matching,
    proof_problems,
    tracked,
)


# `.items()` anywhere on a line, unless that line also sorts.
UNSORTED_ITEMS = re.compile(r"\.items\(\)(?![^\n]*\bsort\b)")

# DECIDED: the slug names a file in the operator's auto-memory store, outside the repo.
# The standing list holds rulings with no code site, so no repo doc carries it.
STANDING_SLUG = "review-standing-decisions"
# The surfaces a review primes from; each must name the slug the memory store holds.
PRIMED_SURFACES = frozenset(
    {
        ".claude/skills/homelab-review/SKILL.md",
        ".claude/agents/skeptic.md",
        ".claude/skills/ha-review/SKILL.md",
    }
)


# Sentences about how every role deploys, matched across line wraps.
DEPLOY_RESTATEMENT = re.compile(
    r"gates no apply|so a rotated value is live before"
    r"|Kustomization's `?wait`? holds (?:the|both) rollouts?"
)


def _deploy_restatements(subject: Subject) -> list[str]:
    folded = " ".join(subject.text.split())
    return [f"says `{m.group()}`" for m in DEPLOY_RESTATEMENT.finditer(folded)]


def _namespace_dir_files() -> list[str]:
    # A role ships its Python from `files/`; only its `tests/` is a namespace directory.
    return tracked("scripts/*", "tests/*", "hosts/tests/*", "k8s/roles/*/tests/*")


def _compiled_offence(subject: Subject) -> list[str]:
    return (
        ["is a compiled module file"] if policy.is_compiled_module(subject.rel) else []
    )


ROWS = (
    Census(
        name="no-compiled-module-file-is-tracked",
        reason=(
            "A tracked pyc runs in place of its unchanged source, and an extension module is "
            "imported before the `.py` beside it, so either one replaces code with bytes no "
            "diff shows. `.gitignore` excludes both, which `git add -f` bypasses. The landing "
            "gate refuses them with the same predicate, `policy.is_compiled_module`; this row "
            "also covers a commit that reaches master another way."
        ),
        files=lambda: tracked("*"),
        offence=_compiled_offence,
        red=(
            Subject("scripts/lib/__pycache__/gh.cpython-314.pyc", ""),
            Subject("scripts/lib/gh.cpython-314-x86_64-linux-gnu.so", ""),
            Subject("scripts/lib/gh.pyc", ""),
        ),
        green=(
            Subject("scripts/lib/gh.py", ""),
            Subject("docs/pycache-notes.md", ""),
        ),
        min_matches=1000,
        must_find=frozenset({"scripts/deploy_tools/land_lib/policy.py"}),
    ),
    Census(
        name="root-claude-md-has-no-self-disclaiming-prose",
        reason=(
            'A line like "read it rather than trusting this one" is prose admitting it cannot '
            "hold the fact it just wrote out. Each such fact has an owner (a hook, a generator, "
            "a test), so cut the restatement to a pointer at that owner. Every session loads "
            "this file."
        ),
        files=lambda: tracked("CLAUDE.md"),
        offence=lines_matching(
            re.compile(
                r"rather than trusting|written here went stale|read it rather",
                re.IGNORECASE,
            )
        ),
        red=(
            Subject("a.md", "the current list; read it rather than trusting this one."),
        ),
        green=(
            Subject(
                "a.md", "`FRAGMENTS` in that generator lists every tunable it reads."
            ),
        ),
        must_find=frozenset({"CLAUDE.md"}),
    ),
    Census(
        name="markdown-carries-no-merge-conflict-marker",
        reason=(
            "A conflict resolved by hand can leave a marker behind, and the docs site renders it, "
            "and the base section after a diff3 `|||||||` line, as prose (#6928). A reader "
            "cannot tell the stale copy from the live one. Delete the marker and the side "
            "master's later edits did not build on. A bare `=======` is left alone, because "
            "it is also a setext heading underline."
        ),
        files=lambda: tracked("*.md"),
        offence=lines_matching(re.compile(r"^(<{7}|\|{7}|>{7})( |$)")),
        red=(
            Subject("a.md", "- live bullet\n||||||| parent of 10ac6bb1e (Page)\n"),
            Subject("a.md", "<<<<<<< HEAD\n- ours\n"),
            Subject("a.md", "- theirs\n>>>>>>> topic\n"),
        ),
        green=(
            Subject("a.md", "Title\n=======\n\n| a | b |\n|---|---|\n"),
            Subject("a.md", "`<<<<<<< HEAD` opens a conflict.\n"),
        ),
        min_matches=300,
        must_find=frozenset(
            {
                "CLAUDE.md",
                "docs/adr/index.md",
            }
        ),
    ),
    Census(
        name="templates-iterate-dicts-sorted",
        reason=(
            "`.items()` renders a dict in insertion order, so reordering the source changes the "
            "rendered bytes with no change in meaning: the manifests role restarts the workload "
            "and image-builder rebuilds. Use `{% for k, v in d | dictsort %}`; keys differing "
            "only by case need `dictsort(true)`. Every `.j2` counts: a `templates/config/` file "
            "is ConfigMap bytes through `payload(ctx, ...)`."
        ),
        files=lambda: tracked("*.j2"),
        offence=lines_matching(UNSORTED_ITEMS),
        red=(Subject("a.j2", "{% for key, value in k8s_psa_labels.items() %}"),),
        green=(
            Subject("a.j2", "{% for key, value in k8s_psa_labels | dictsort %}"),
            Subject("b.j2", "{% for key, value in labels.items() | sort %}"),
        ),
        min_matches=303,
        must_find=frozenset({"k8s/roles/karma/templates/config/karma.yaml.j2"}),
    ),
    Census(
        name="no-init-py-in-namespace-dirs",
        reason=(
            "`scripts/`, `tests/` and a role's `tests/` resolve as PEP 420 namespace "
            "packages. An `__init__.py` renames every test module beneath it, which breaks the "
            "basename-unique convention and the `from <dir> import <mod>` form `scripts/` "
            "importers use. An editor or a scaffolding tool adds one silently."
        ),
        files=_namespace_dir_files,
        offence=lambda s: (
            ["is an __init__.py"] if s.rel.endswith("/__init__.py") else []
        ),
        red=(
            Subject("scripts/lib/__init__.py", ""),
            Subject("k8s/roles/svc/tests/__init__.py", ""),
        ),
        green=(Subject("scripts/lib/yaml_fast.py", ""),),
        min_matches=500,
        must_find=frozenset({"scripts/lib/yaml_fast.py", "tests/_helpers.py"}),
    ),
    Census(
        name="host-package-units-are-named-homelab",
        reason=(
            "`homelab-reconcile` stops, starts and restarts only `homelab-*` units, and "
            "`prerm` stops only those. A unit a host package ships under any other name is "
            "never stopped when the manifest drops it, and an Ansible-era unit of the same "
            "name collides with it on the host. Rename the unit `homelab-<name>` and list "
            "the Ansible-era unit as a legacy entry (docs/deploy/homelab-render.md, *Shared names for the host slices*)."
        ),
        files=_host_package_units,
        offence=lambda s: (
            []
            if s.rel.startswith("homelab-")
            else [f"shipped by {s.text} is not named homelab-*"]
        ),
        red=(
            Subject(
                "pi-sd-health.timer", "hosts/components/pi-heartbeats/component.yml"
            ),
        ),
        green=(
            Subject(
                "homelab-pi-sd-health.timer",
                "hosts/components/pi-heartbeats/component.yml",
            ),
        ),
        must_find=frozenset(
            {
                "homelab-updater.service",
                "homelab-updater.timer",
                "homelab-reconcile.service",
                "homelab-pi-sd-health.timer",
                "homelab-pi-gz-integrity.timer",
                "homelab-pi-watchdog-health.timer",
                "homelab-pi-audit-health.timer",
            }
        ),
    ),
    Census(
        name="review-surfaces-name-the-standing-slug",
        reason=(
            "Each surface a review primes from must name "
            f"`{STANDING_SLUG}`, the slug the operator's auto-memory store holds."
        ),
        files=lambda: sorted(PRIMED_SURFACES),
        offence=lambda s: (
            [] if STANDING_SLUG in s.text else [f"does not name {STANDING_SLUG}"]
        ),
        red=(Subject("a.md", "prime from the standing list first"),),
        green=(Subject("a.md", f"prime from `{STANDING_SLUG}` first"),),
        min_matches=len(PRIMED_SURFACES),
        must_find=PRIMED_SURFACES,
    ),
    Census(
        name="role-docs-do-not-restate-how-every-role-deploys",
        reason=(
            "Flux applies every merged change, substitutes each Secret and waits for the "
            "rollout, the same for every role. A role file that says so again drifts when the "
            "deploy plane changes. `docs/deploy/flux-deploy-plane.md` and "
            "`docs/deploy/secret-rotation.md` hold these facts; a role file keeps only what is "
            "special to its service. The two media roles left out still carry the sentences."
        ),
        files=lambda: tracked(
            "k8s/roles/*/CLAUDE.md",
            ":!k8s/roles/radarr/CLAUDE.md",
            ":!k8s/roles/sonarr/CLAUDE.md",
        ),
        offence=_deploy_restatements,
        red=(
            Subject("a.md", "`k8s_autodeploy: true` gates no\n  apply."),
            Subject("a.md", "so a rotated\n  value is live before it reconciles."),
            Subject("a.md", "The Kustomization's `wait` holds the\n  rollout."),
        ),
        green=(
            Subject("a.md", "`k8s_autodeploy: false` is about the revert."),
            Subject(
                "a.md", "A node that goes NotReady fails the Kustomization's wait."
            ),
        ),
        min_matches=70,
        must_find=frozenset({"k8s/roles/speedtest/CLAUDE.md"}),
    ),
    Census(
        name="no-template-hand-writes-depends-on",
        reason=(
            "The renderer generates every Flux `dependsOn` from toposort.py's map, so the play "
            "and Flux order roles by one source (D4.2). A hand-written edge would drift from "
            "it. A role's manifests come from its `builder.py` and `builder_lib/`, and from the "
            "templates they still render; no k8s role applies a static manifest from `files/`. "
            "A builder names the key quoted (a dict key, a subscript, `setdefault`) or as a "
            "keyword argument. Left out: the flux role's vendored `gotk-components.yaml`, whose "
            "CRD schema names the field, and `docs/`'s examples."
        ),
        files=lambda: [
            rel
            for rel in tracked("k8s/roles/*", "k8s/templates/*")
            if rel.startswith("k8s/templates/")
            or rel.split("/")[3:4] in (["templates"], ["builder.py"], ["builder_lib"])
        ],
        offence=lines_matching(
            re.compile(r"\bdependsOn\s*:|[\"']dependsOn[\"']|\bdependsOn\s*=")
        ),
        red=(
            Subject("t.yaml.j2", "spec:\n  dependsOn:\n    - name: traefik\n"),
            Subject("builder.py", 'spec = {"dependsOn": [{"name": "traefik"}]}\n'),
            Subject("builder.py", 'doc["spec"]["dependsOn"] = [{"name": "traefik"}]\n'),
            Subject("builder.py", "spec.setdefault('dependsOn', [])\n"),
            Subject("builder.py", 'spec = dict(dependsOn=[{"name": "traefik"}])\n'),
        ),
        green=(
            Subject("t.yaml.j2", "spec:\n  path: ./cluster/x\n"),
            Subject("builder.py", 'doc["spec"]["path"] = "./cluster/x"\n'),
        ),
        min_matches=149,
        must_find=frozenset(
            {
                "k8s/templates/Dockerfile-sports-python.j2",
                "k8s/roles/karma/templates/config/karma.yaml.j2",
                "k8s/roles/pihole/builder.py",
                "k8s/roles/crowdsec/builder_lib/engine.py",
            }
        ),
    ),
)

ROWS += CONFIG_ROWS
ROWS += (
    HOST_SCRIPTS_LOG_TO_THEIR_UNITS_STREAM,
    SHIMMED_PATHS,
    PREPENDED_PATHS,
    RESET_PATHS,
    TEST_SCRIPT_BODIES,
    ETCD_SNAPSHOT_LONG_FLAGS,
    RUNBOOK_EXEC_ARGUMENTS_ARE_LITERAL,
    RUNBOOK_K3S_COMMANDS_CARRY_SUDO,
    KUBECTL_WRITES_RUN_AS_ADMIN,
    AGENTS_LIMIT_TOOLS_WITH_THE_TOOLS_KEY,
    COMPONENT_TIMERS_CARRY_A_CONTRACT,
    A_CHECKS_SCHEDULE_LIVES_IN_ITS_ENTRY,
    PREK_FILES_PATHS_RESOLVE,
    ROLE_FILES_CITE_REAL_PYTHON_PATHS,
    UNITS_REACHING_THE_CLUSTER_SET_KUBECONFIG,
    VOCABULARY_COPIES_IMPORT_THEIR_OWNER,
    INSTRUCTIONS_CITE_NO_PROVENANCE_TICKET,
    REVIEW_SKILLS_LIST_LEDGERS_FROM_ANY_USERS_STORE,
    READ_ONLY_REVIEW_SKILLS_WRITE_NO_TRACKED_FILE,
    COMMENTS_CITE_NO_TICKET,
    COMMENTS_CARRY_NO_DATE,
    COMMENTS_DRAW_NO_RULER,
    NO_FILE_CITES_A_DELETED_PLAN,
    RENDERER_LIB_WRITES_YAML_THROUGH_MANIFEST_YAML,
    HOST_KEYS_IN_GROUP_VARS_HAVE_A_READER,
    LIVE_DOCS_NAME_NO_ANSIBLE,
    DOCS_MENTIONS_RESOLVE,
    BOOT_NETWORK_ONESHOTS_RETRY,
    BYTE_RATE_PANELS_CARRY_A_BYTE_RATE_UNIT,
    CLAUDE_READERS_MATCH_THE_DESKTOP_APP,
    THE_PI_IS_NAMED_DANIEL_PI0,
    DOCS_SEARCH_AUTH_LOG_FOR_SIGN_INS,
    BREAK_GLASS_LISTS_EVERY_SCENARIO,
    RUNBOOKS_UNMASK_WHAT_THEY_MASK,
    DOCS_NAME_UNITS_AS_THEY_SHIP,
)

_IDS = [row.name for row in ROWS]


@pytest.mark.parametrize("row", ROWS, ids=_IDS)
def test_census_row_holds_on_the_tree(row: Census):
    # fact: .claude/skills/homelab-review/SKILL.md#2. Prime from memory FIRST (the signal-booster — do this before dispatching)
    problems = check(row)
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("row", ROWS, ids=_IDS)
def test_census_row_flags_its_red_subjects_and_passes_its_green_ones(row: Census):
    assert not proof_problems(row)
