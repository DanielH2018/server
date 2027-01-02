"""Host Python runs through uv, on a pinned interpreter, and only that way.

A host's system interpreter is its Ubuntu release's python3, which moves only with a release
upgrade, while the repo's pinned interpreter moves with the repo. When the two differ, a script
run by `/usr/bin/python3` parses newer syntax in CI and SyntaxErrors on the host -- silently,
in the case of session-health.py, whose wrapper routes stderr to /dev/null and exits 0 by
design. Host scripts therefore run the pinned interpreter through uv. A new unit, cron entry or
hook wrapper reaching for `/usr/bin/python3`, or for a bare `python3` that cron's PATH resolves
to the same file, puts one script on the release's interpreter with nothing left to notice, so
this file guards that route rather than the syntax level.

Container contexts are deliberately out of scope: a Dockerfile or container healthcheck names the
interpreter inside its own digest-pinned image, which has nothing to do with the host.
"""

import re
from pathlib import Path

import pytest
from _helpers import REPO as _REPO

import _role_installs
from lib.estate import shared_vars
from lib.git import tracked_matching
from lib.repo_paths import BUILDER_FILE, K8S_ROLES


_SEARCH_ROOTS = ("k8s/roles", "hosts/components", ".claude/hooks")
_SUFFIXES = (".j2", ".yml", ".sh")


def _files_under(root: str, skip_dirs: tuple[str, ...] = ()) -> list[Path]:
    return tracked_matching(
        _REPO, *(f"{root}/**/*{suffix}" for suffix in _SUFFIXES), skip_dirs=skip_dirs
    )


# A container's own interpreter, not the host's.
_CONTAINER_CONTEXT = re.compile(
    r"Dockerfile|docker-compose|deployment\.yaml|healthcheck"
)

# The checkout sync keeps uv's self-healing download: hard-failing on a missing interpreter would
# block every landing, including the fix.
_DOWNLOADS_EXEMPT = frozenset({"homelab-checkout-sync.service.j2"})


def _candidate_files():
    for root in _SEARCH_ROOTS:
        for path in _files_under(root):
            # Match the repo-relative path, never the absolute one: a checkout directory
            # carrying one of these words (a worktree named for the healthchecks service, say)
            # would otherwise exclude every file and leave BOTH assertions below vacuously
            # true. DECIDED: relative_to(_REPO), not a suffix match -- the container contexts
            # this skips are named by their in-repo path.
            rel = path.relative_to(_REPO)
            if "archive" in rel.parts or _CONTAINER_CONTEXT.search(str(rel)):
                continue
            yield path


def _offending_lines(needle: str):
    for path in _candidate_files():
        for n, line in enumerate(path.read_text().splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("#") or _CONTAINER_CONTEXT.search(line):
                continue
            if needle in line:
                yield f"{path.relative_to(_REPO)}:{n}: {stripped[:100]}"


def _pinned_uv_commands() -> list[tuple[Path, str]]:
    """Each `uv run` that names an interpreter, its backslash continuations joined.

    A `uv run` with no `--python` uses the repo project's environment on purpose, as
    run-hook.sh's `--project` arm and secret-rotation-audit.sh.j2 do.
    """
    return [
        (path, line.strip())
        for path in _candidate_files()
        for line in re.sub(r"\\\n\s*", " ", path.read_text()).splitlines()
        if "uv run" in line and "--python" in line and not line.lstrip().startswith("#")
    ]


_SYSTEM_INTERPRETER_EXEMPT = {
    "homelab-builder.service.j2": (
        "a uv install ahead of the builder would be a step that can stop every host's updates "
        "outside the builder's report-once logic. The builder and the hosts/lib/ modules it "
        "imports are stdlib-only, as hosts/lib/tests/package_builder/test_builder_component.py "
        "holds by importing them on /usr/bin/python3. The render it runs stays on the built "
        "tree's pin through uv"
    ),
    "homelab-apt-repo.service.j2": (
        "runs only the stdlib's `http.server`, so no repo code runs under it; the unit "
        "is DynamicUser with ProtectHome=yes, which cannot reach the uv-installed interpreters "
        "under a user's home"
    ),
    "homelab-repo-sign.service.j2": (
        "the signer cannot read the interpreters uv installs under the builder's 0700 state "
        "directory, and a second uv install would be one more task that can fail the attended "
        "apply. The script and the host_lib.py it imports are stdlib-only, and the package's "
        "python3 (>= 3.14) dependency is the floor they keep, as homelab-reconcile's is"
    ),
}


def _system_interpreter_lines():
    """(template basename, offending line) for every `/usr/bin/python3` invocation."""
    return [
        (line.split(":", 1)[0].rsplit("/", 1)[-1], line)
        for line in _offending_lines("/usr/bin/python3")
    ]


def test_no_host_invocation_uses_the_system_interpreter():
    offenders = sorted(
        line
        for name, line in _system_interpreter_lines()
        if name not in _SYSTEM_INTERPRETER_EXEMPT
    ) + sorted(_offending_lines("/usr/local/bin/python3"))
    assert not offenders, (
        "these name an interpreter instead of running through `uv run` on the pinned one:\n  "
        + "\n  ".join(offenders)
    )


def test_every_system_interpreter_exemption_is_still_used():
    """A stale exemption would let the next unit of that name back out of the rule."""
    used = {name for name, _ in _system_interpreter_lines()}
    assert set(_SYSTEM_INTERPRETER_EXEMPT) <= used


def test_the_pin_is_enforced_everywhere_except_the_deploy_pipeline():
    """uv downloads a missing interpreter by default, so the pin holds only with
    `--no-python-downloads`. `--no-project` stops uv syncing whatever project the unit's working
    directory sits in; a WorkingDirectory inside the checkout is one.

    homelab-checkout-sync must not gain the first flag: a hard failure there blocks every
    landing, including the one that ships the correction.
    """
    commands = _pinned_uv_commands()
    # A unit whose command wraps before `--python`, so the scan joins continuations.
    assert "claude-triage-poll.service.j2" in {path.name for path, _ in commands}
    missing = [
        f"{path.relative_to(_REPO)} lacks {flag}: {command[:100]}"
        for path, command in commands
        for flag in ("--no-project", "--no-python-downloads")
        if flag not in command
        and not (flag == "--no-python-downloads" and path.name in _DOWNLOADS_EXEMPT)
    ]
    assert not missing, "\n  ".join(missing)
    exempt = {
        path.name: command
        for path, command in commands
        if path.name in _DOWNLOADS_EXEMPT
    }
    assert set(exempt) == _DOWNLOADS_EXEMPT, "drop the exemption that matches no unit"
    assert not [name for name, c in exempt.items() if "--no-python-downloads" in c]


def test_a_units_python_install_is_quiet():
    """Without -q, every run of a unit logs `Python <pin> is already installed`."""
    installs = [
        (path.name, line.strip())
        for path in tracked_matching(_REPO, "hosts/components/**/*.service*")
        for line in re.sub(r"\\\n\s*", " ", path.read_text()).splitlines()
        if "uv python install" in line and not line.lstrip().startswith("#")
    ]
    assert "claude-triage-poll.service.j2" in {name for name, _ in installs}
    assert not [f"{name}: {line}" for name, line in installs if " -q " not in line]


def test_hook_wrappers_pin_the_same_version_as_ansible():
    """The hooks are plain shell, not Ansible templates, so they carry the version as a literal
    and cannot interpolate host_python_version. Nothing else couples the two, so a bump to the
    Ansible pin would leave the hooks silently requesting an interpreter the hosts no longer
    install — and these are the wrappers that route stderr to /dev/null."""
    pin = shared_vars()["host_python_version"]
    offenders = []
    for path in sorted((_REPO / ".claude/hooks").glob("*.sh")):
        for n, line in enumerate(path.read_text().splitlines(), 1):
            stripped = line.strip()
            if "--python" not in stripped or stripped.startswith("#"):
                continue
            if f"--python {pin}" not in stripped:
                offenders.append(f"{path.name}:{n}: {stripped[:100]}")

    assert not offenders, (
        f"these request an interpreter other than the host Python pin ({pin}, from "
        "estate/vars.yml):\n  " + "\n  ".join(offenders)
    )


_COMMAND_POSITION = (
    r"""(?:^(?<!\\\n)|\$\(|<\(|[;|&]|\bexec\s|ExecStart=[-@+!:]*|\bjob:\s*["']?)\s*"""
)


def _shebang_runs(text: str, installed: list[str]) -> list[str]:
    """The installed `.py` paths `text` runs as a command word rather than as uv's argument.

    A path `_role_installs` reads as a `--no-project` command's script is uv's argument, so a
    YAML folded scalar that puts the path at the start of its own line is not a command word.
    """
    if not installed:
        return []
    pattern = re.compile(
        _COMMAND_POSITION + "(" + "|".join(map(re.escape, installed)) + r")(?![\w.-])",
        re.MULTILINE,
    )
    through_uv = set(_role_installs.no_project_spans(text))
    return [m.group(1) for m in pattern.finditer(text) if m.span(1) not in through_uv]


def test_no_installed_script_runs_by_its_shebang():
    """A role script's `#!/usr/bin/env python3` is the host's system python3, so running it by path
    escapes the pin the tests above enforce on command strings."""
    installed = sorted(
        live for live in _role_installs.install_map() if "{{" not in live
    )
    # Non-vacuous: a script the backup-health timer runs must be in the census this scans for.
    assert (
        "/usr/lib/homelab/longhorn-backup-health/longhorn_backup_health.py" in installed
    )
    scanned = [
        path
        for root in ("k8s/roles", "hosts/components")
        for path in _files_under(root, skip_dirs=("tests",))
    ]
    # Non-vacuous: a k8s role's script and a component's unit must be in the list this scans.
    assert K8S_ROLES / "node-exporter/files/iscsi-sessions.sh" in scanned
    assert (
        _role_installs.COMPONENTS / "builder/units/homelab-builder.service.j2"
    ) in scanned
    offenders = [
        f"{path.relative_to(_REPO)}: {live}"
        for path in scanned
        for live in _shebang_runs(_role_installs.command_text(path), installed)
    ]
    assert not offenders, (
        "these run an installed role script by path, so its shebang picks the host's system "
        "Python. Run it through `/usr/bin/uv run --no-project --no-python-downloads "
        "--python {{ host_python_version }} <path>`:\n  " + "\n  ".join(offenders)
    )


def test_a_script_run_by_path_is_flagged():
    text = 'done < <(/usr/local/bin/x.py "$ROOT" 2>/dev/null)'
    assert _shebang_runs(text, ["/usr/local/bin/x.py"]) == ["/usr/local/bin/x.py"]


def test_a_script_run_through_uv_is_clean():
    folded = (
        "    cmd: >-\n"
        "      /usr/bin/uv run --no-project --no-python-downloads --python 3.14.6\n"
        "      /usr/local/bin/x.py\n"
    )
    assert _shebang_runs(folded, ["/usr/local/bin/x.py"]) == []


# A bare `python3` word, wherever it sits: PATH picks it, and under cron's PATH that is the system
# python3, not the pin. A path (`/usr/bin/python3`) and a package or flag name (`python3-venv`,
# `--python 3.14.6`) do not match.
# DECIDED: match the word, not a command position, because `_COMMAND_POSITION` misses shell
# keywords, an env assignment, `sudo` and a cron user field, and a list of shell grammar stays
# one shape short.
_BARE_PYTHON3 = re.compile(r"(?<![\w./@-])python3(?:\.\d+)?(?![\w./:@-])")
_HOST_SCRIPT = _REPO / "hosts/components/aide-scan/templates/aide-check.sh.j2"
_K8S = K8S_ROLES


def _embedded_in_a_manifest(path) -> bool:
    """Whether the role's builder embeds it.

    Such a script ships in a ConfigMap and runs in a pod, as the restore drill's does.
    """
    builder = path.parent.parent / BUILDER_FILE
    return builder.is_file() and f'payload(ctx, "{path.name}")' in builder.read_text()


def _runs_in_a_container(path) -> bool:
    """A k8s role's payload template, or a `.sh.j2` its builder embeds.

    Its `python3` is the container image's interpreter, not the host's. A `.sh.j2` that no
    builder embeds is treated as a host script.
    """
    try:
        parts = path.relative_to(_K8S).parts
    except ValueError:
        return False
    if len(parts) < 3 or parts[1] != "templates":
        return False
    return parts[2] == "config" or _embedded_in_a_manifest(path)


def _bare_python3_lines(text: str) -> list[int]:
    """The line numbers in `text` that name `python3` bare, skipping comments and container
    contexts the same way `_offending_lines` does."""
    hits = []
    for n, line in enumerate(text.splitlines(), 1):
        if line.strip().startswith("#") or _CONTAINER_CONTEXT.search(line):
            continue
        if _BARE_PYTHON3.search(line):
            hits.append(n)
    return hits


def test_no_host_invocation_runs_a_bare_python3():
    candidates = [p for p in _candidate_files() if not _runs_in_a_container(p)]
    # Non-vacuous: a host component's script must be in the census this scans.
    assert _HOST_SCRIPT in candidates
    offenders = sorted(
        f"{path.relative_to(_REPO)}:{n}: {path.read_text().splitlines()[n - 1].strip()[:100]}"
        for path in candidates
        for n in _bare_python3_lines(path.read_text())
    )
    assert not offenders, (
        "these run `python3` by name, which resolves to the host's system Python (its Ubuntu "
        "release's python3) under cron's PATH. Ship the code as a `.py` in the role's `files/` and "
        "run it by path through `/usr/bin/uv run --no-project --no-python-downloads "
        "--python {{ host_python_version }} /opt/<dir>/<name>.py`. An inline `python -c` "
        "fails the stdlib-only census (tests/_role_installs.py):\n  "
        + "\n  ".join(offenders)
    )


@pytest.mark.parametrize(
    "line",
    [
        "  elif ! CURRENT_PREFIX6=$(python3 -c 'import ipaddress' \"$CURRENT_IP6\" 2>/dev/null); then",
        "*/5 * * * * root python3 /x",
        "python3.12 -c 1",
    ],
)
def test_a_bare_python3_call_is_flagged(line):
    assert _bare_python3_lines(line) == [1]


def test_a_k8s_payload_runs_in_a_container_and_a_host_script_beside_it_does_not():
    drill = _K8S / "longhorn-restore-drill/templates/longhorn-restore-drill.sh.j2"
    assert _runs_in_a_container(drill)
    assert _runs_in_a_container(_K8S / "configarr/templates/config/config.yml.j2")
    assert not _runs_in_a_container(_HOST_SCRIPT)
    assert not _runs_in_a_container(_REPO / "hosts/components/x/templates/y.yml.j2")
