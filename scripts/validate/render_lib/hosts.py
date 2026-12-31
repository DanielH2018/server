"""The hosts family of `render_templates.py`: every file the host packages ship, checked as shipped.

Renders each package under `hosts/` once through the host renderer
(`scripts/renderer/renderer_lib/host.py`), so every check reads the bytes a host installs. A
component no host package lists renders through a package of its own. The renderer refuses a
template that reads a name nothing defines, and names the template. It stops at the first one.

  systemd units  `systemd-analyze verify`, each unit with its drop-ins laid out beside it. Each
                 host package installs with every shared package, so a host's drop-in over the
                 shared `homelab-updater.timer` is verified over that timer.
  shell scripts  `bash -n` and shellcheck, on each file whose first line names a shell
                 (`validate_lib/shell_lint.py`).
  polkit rules   `node --check`. Without `node` on PATH the run prints a skip and passes: GitHub's
                 runner images carry it, so only a workstation takes that path.
  YAML files     parsed.

Two checks keep the run from passing over nothing. It fails unless it verified
`homelab-updater.timer`, and it fails on a template under `hosts/` that no package loads, because
the checks above never read that template's output.

`systemd-analyze verify`'s EXIT STATUS is ignored — measured on systemd 255.4, it is 0 on
`SuccessExitStatuss=75` (a typo'd key) and on `TimeoutStartSec=6zz0min` (an unparsable value) on
at least one host, even though both print a diagnostic line. The only reliable signal is stderr:
a line attributed to the rendered unit's own path (`<tmp>/<unit>:<line>: ...`) matching
`Unknown key|Failed to parse|Assignment outside of section` — `Unknown key`, not the
`Unknown key name` systemd 255 prints, because v257 reworded that one message and the narrower
pattern silently matched nothing on the systemd 259 the ubuntu-26.04 runner carries.
`--man=no --recursive-errors=no`
drops `k3s.service: Failed to open ... Permission denied` noise from a followed `After=`/`Wants=`
target that systemd-analyze cannot read outside its normal unit search path, and a bare
`Command ... is not executable` (no `path:line:` prefix, so it never matches the attribution
check) is deliberately not a failure — this check proves the unit PARSES, not that its ExecStart
binary exists on the render host.

The unit check is structural: it catches a typo'd DIRECTIVE KEY, not a wrong value
(`TimeoutStartSec=45min` when the intent was 60) or a misspelled `OnFailure=` TARGET —
`--recursive-errors=no` suppresses the line that would name a target unit systemd can't find.

A missing `systemd-analyze` or shellcheck fails the run, so a missing tool never reads as a pass.
"""

import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

import jinja2
import yaml

from lib import yaml_fast
from lib.render_guard import dump_numbered
from renderer.renderer_lib import host as host_mode
from validate.validate_lib.host_specs import load_package
from validate.validate_lib.scratch import SCRATCH_ROOT
from validate.validate_lib.shell_lint import is_shell, shell_errors

HOSTS = host_mode.HOSTS

# `Unknown key` matches both wordings systemd has used: v257 dropped the ` name` and squared the
# section brackets, so the old `Unknown key name` matches nothing on systemd 259 and the check would
# go vacuous. A line about a followed unit or an ExecStart binary carries no `:<lineno>:`, so it is
# not flagged.
_FAIL_MESSAGE = re.compile(r"Unknown key|Failed to parse|Assignment outside of section")

# A render that emits nothing must fail rather than verify zero units.
HOST_NAMED_MEMBER = "homelab-updater.timer"

# Directories under `hosts/` that hold no host package.
_NOT_A_HOST = frozenset({"components", "packages", "lib", "keys"})

# Scripts whose text is upstream's, so shellcheck does not read them. Each keeps its name in Verdicts.
_UPSTREAM_SCRIPTS = ("homelab-daniel-pi0: /usr/lib/homelab/log2ram",)

# Each checked thing by name, mapped to its error, or to None when it is clean.
Verdicts = dict[str, str | None]


def systemd_verify(unit_path: Path, systemd_analyze_bin: str) -> str | None:
    """Run `systemd-analyze verify` on the rendered unit; return an error string, or None.

    The exit status is ignored by design — see the module docstring for the measured cases
    where it reads 0 on a unit systemd itself printed a diagnostic for. The verdict comes from
    scanning stderr for a line matching `_FAIL_MESSAGE` and attributed either to `unit_path`'s
    own path or to a drop-in under `<unit_path>.d/`. systemd-analyze reads that directory
    beside the unit and names the drop-in's own path in its diagnostic, so a check keyed on
    the unit's path alone passed a typo'd drop-in.
    """
    proc = subprocess.run(
        [
            systemd_analyze_bin,
            "verify",
            "--man=no",
            "--recursive-errors=no",
            str(unit_path),
        ],
        capture_output=True,
        text=True,
    )
    prefixes = (f"{unit_path}:", f"{unit_path}.d/")
    hits = [
        line
        for line in proc.stderr.splitlines()
        if line.startswith(prefixes) and _FAIL_MESSAGE.search(line)
    ]
    if hits:
        return "\n".join(hits)
    return None


def render_component(name: str, hosts_root: Path, scratch: Path) -> host_mode.Package:
    """Component `name` rendered through a package of its own, built under `scratch`.

    A component no host package lists yet still ships, in the host package that later lists
    it, so its files are checked now. The scratch tree links the real component,
    `hosts/lib/` and `hosts/keys/`; the renderer resolves links before its containment checks.
    """
    root = scratch / "hosts"
    (root / "components").mkdir(parents=True)
    (root / "components" / name).symlink_to(
        (hosts_root / "components" / name).resolve()
    )
    (root / "lib").symlink_to((hosts_root / "lib").resolve())
    (root / "keys").symlink_to((hosts_root / "keys").resolve())
    package = f"component-{name}"
    spec = root / "packages" / package / "package.yml"
    spec.parent.mkdir(parents=True)
    spec.write_text(f"components: [{name}]\n")
    return host_mode.render_package(package, hosts_root=root)


def package_groups(
    hosts_root: Path, scratch: Path
) -> list[tuple[str, list[host_mode.Package]]]:
    """Each set of packages that installs together, labelled, as the host renderer emits it.

    Every host package is grouped with every shared package, so a host's drop-in over a
    shared unit, such as its `homelab-updater.timer` schedule, is verified over that unit.
    The `shared` group holds the shared packages and every component no package lists.
    """
    shared_specs = sorted((hosts_root / "packages").glob("*/package.yml"))
    shared = [
        host_mode.render_package(spec.parent.name, hosts_root=hosts_root)
        for spec in shared_specs
    ]
    host_specs = [
        spec
        for spec in sorted(hosts_root.glob("*/package.yml"))
        if spec.parent.name not in _NOT_A_HOST
    ]
    listed = {
        component
        for spec in shared_specs + host_specs
        for component in load_package(spec).components
    }
    orphans = [
        render_component(spec.parent.name, hosts_root, scratch / spec.parent.name)
        for spec in sorted((hosts_root / "components").glob("*/component.yml"))
        if spec.parent.name not in listed
    ]
    groups = [("shared", shared + orphans)]
    groups += [
        (
            spec.parent.name,
            shared + [host_mode.render_host(spec.parent.name, hosts_root=hosts_root)],
        )
        for spec in host_specs
    ]
    return groups


@contextmanager
def _loaded_templates() -> Generator[set[Path]]:
    """The file of each template Jinja loads while the block runs, resolved.

    The renderer keeps no record of the templates it read, so the block wraps the one Jinja
    method every load goes through.
    """
    loaded: set[Path] = set()
    real = jinja2.FileSystemLoader.get_source

    def get_source(
        self: jinja2.FileSystemLoader, environment: jinja2.Environment, template: str
    ) -> tuple[str, str, Callable[[], bool]]:
        found = real(self, environment, template)
        loaded.add(Path(found[1]).resolve())
        return found

    jinja2.FileSystemLoader.get_source = get_source
    try:
        yield loaded
    finally:
        jinja2.FileSystemLoader.get_source = real


def check_unit_group(
    packages: list[host_mode.Package], out_dir: Path, systemd_analyze_bin: str
) -> Verdicts:
    """Lay out one group's unit directory under `out_dir` and verify every unit in it.

    A drop-in whose target unit no package in the group ships is verified over a stub unit of
    that name, which carries nothing the drop-in could be blamed for.
    """
    units: list[str] = []
    for package in packages:
        units += package.units()
        for dst, (content, _) in package.files.items():
            path = PurePosixPath(dst)
            if path.is_relative_to(host_mode.UNIT_DIR):
                target = out_dir / path.relative_to(host_mode.UNIT_DIR)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
    for dropin_dir in sorted(out_dir.glob("*.d")):
        unit = dropin_dir.name.removesuffix(".d")
        if unit.endswith(host_mode.UNIT_SUFFIXES) and unit not in units:
            (out_dir / unit).write_text("[Unit]\nDescription=stub\n")
            units.append(unit)
    verdicts: Verdicts = {}
    for unit in sorted(units):
        err = systemd_verify(out_dir / unit, systemd_analyze_bin)
        if err:
            print(f"\n----- rendered {unit} -----", file=sys.stderr)
            dump_numbered((out_dir / unit).read_text())
        verdicts[unit] = err and f"systemd-analyze verify: {err}"
    return verdicts


def _polkit_error(rule: bytes, node_bin: str) -> str | None:
    # node takes the module type from a suffix, and `.rules` is none it knows.
    with tempfile.NamedTemporaryFile(suffix=".js", dir=SCRATCH_ROOT) as script:
        script.write(rule)
        script.flush()
        proc = subprocess.run(
            [node_bin, "--check", script.name], capture_output=True, text=True
        )
    if proc.returncode == 0:
        return None
    return f"node --check: {proc.stderr.strip() or f'exited {proc.returncode}'}"


def _yaml_error(text: bytes) -> str | None:
    try:
        list(yaml_fast.safe_load_all(text))
    except yaml.YAMLError as exc:
        return f"invalid YAML: {exc}"
    return None


def check_files(
    packages: list[host_mode.Package],
    which: Callable[[str], str | None] = shutil.which,
) -> Verdicts:
    """Check every shell script, polkit rule and YAML file `packages` ship.

    Args:
        packages: The packages, each under its own name in the verdicts.
        which: The PATH lookup for shellcheck and node; a test passes its own.
    """
    shipped = {
        f"{package.name}: {dst}": content
        for package in packages
        for dst, (content, _) in package.files.items()
    }
    scripts = {name: text for name, text in shipped.items() if is_shell(text)}
    verdicts: Verdicts = dict.fromkeys(scripts) | shell_errors(
        scripts, upstream=_UPSTREAM_SCRIPTS, which=which
    )
    node_bin = which("node")
    for name, content in shipped.items():
        if "/polkit-1/rules.d/" in name:
            if node_bin:
                verdicts[name] = _polkit_error(content, node_bin)
            else:
                print(f"  [skip] {name}: node not on PATH, so its syntax is unchecked")
        elif name.endswith((".yaml", ".yml")):
            verdicts[name] = _yaml_error(content)
    return verdicts


def unloaded_templates(hosts_root: Path, loaded: set[Path]) -> Verdicts:
    """Each template under `hosts_root` that is not in `loaded`, a test's fixture excepted."""
    return {
        f"hosts/{path.relative_to(hosts_root)}": "no package render loads this template"
        for path in sorted(hosts_root.rglob("*.j2"))
        if path.resolve() not in loaded
        and "tests" not in path.relative_to(hosts_root).parts
    }


def run(
    ok: Callable[[str], None],
    hosts_root: Path = HOSTS,
    which: Callable[[str], str | None] = shutil.which,
) -> tuple[int, int]:
    """Render every package under `hosts_root` once, and check each file it ships.

    Args:
        ok: Prints the `[ok]` line of each clean unit and file.
        hosts_root: The `hosts/` tree whose packages are rendered; a test passes a fixture.
        which: The PATH lookup for each tool; a test passes its own.

    Returns:
        (units and files checked, failures). A missing systemd-analyze, a package that does not
        render and a render without `HOST_NAMED_MEMBER` are one failure each.
    """
    systemd_analyze_bin = which("systemd-analyze")
    if not systemd_analyze_bin:
        print(
            "  [FAIL] systemd-analyze not found on PATH, so no unit can be checked.",
            file=sys.stderr,
        )
        return 0, 1
    verdicts: Verdicts = {}
    with tempfile.TemporaryDirectory(
        prefix="render-templates-hosts-", dir=SCRATCH_ROOT
    ) as tmp:
        try:
            with _loaded_templates() as loaded:
                groups = package_groups(hosts_root, Path(tmp) / "components")
        except (host_mode.RenderRefused, host_mode.RenderError) as exc:
            print(f"  [FAIL] hosts/: the host render failed: {exc}", file=sys.stderr)
            return 0, 1
        for label, packages in groups:
            units = check_unit_group(
                packages, Path(tmp) / "units" / label, systemd_analyze_bin
            )
            verdicts |= {f"hosts/{label}: {unit}": err for unit, err in units.items()}
    if not any(name.endswith(f": {HOST_NAMED_MEMBER}") for name in verdicts):
        verdicts["hosts/"] = f"no render emitted {HOST_NAMED_MEMBER}"
    distinct = {p.name: p for _, packages in groups for p in packages}
    verdicts |= check_files(list(distinct.values()), which)
    verdicts |= unloaded_templates(hosts_root, loaded)
    for name, err in verdicts.items():
        if err:
            print(f"  [FAIL] {name}: {err}", file=sys.stderr)
        else:
            ok(f"  [ok]   {name}")
    return len(verdicts), sum(1 for err in verdicts.values() if err)
