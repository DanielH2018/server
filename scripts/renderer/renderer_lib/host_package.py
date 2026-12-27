"""The `Package` a host or shared package renders to, and the `nfpm.yaml` it writes.

`host.py` builds a `Package` from a spec and writes it; this module holds the value itself:
the files, links, scripts, dependencies and pinned tools a render collected, and the nfpm spec
that lists them. `host.py` re-exports `Package` and the constants below, which its callers and
tests read through `host_mode`.
"""

from dataclasses import dataclass, field
from pathlib import PurePosixPath

from renderer.renderer_lib.manifest_yaml import dump

from renderer.renderer_lib.host_manifest import DROPIN, UNIT_DIR
from renderer.renderer_lib.host_tools import Pin, tool_path

# Kept out of the render so a render changes only when content does; nfpm expands it at build time.
VERSION_FIELD = "${HOMELAB_VERSION}"

# `preinst` refuses a hostname mismatch, so only a host package may list it.
MAINTAINER_SCRIPTS = {
    "preinst": "preinstall",
    "postinst": "postinstall",
    "prerm": "preremove",
}
UNIT_SUFFIXES = (".service", ".timer", ".socket", ".path")


@dataclass(frozen=True)
class Check:
    """One entry of a component's `checks:` map (`host_checks.py` has each key's meaning)."""

    timer: str
    about: str
    deadline_s: int
    on_calendar: str | None = None
    every: str | None = None
    severity: str = "warning"
    own_rule: str | None = None


@dataclass
class Package:
    """One rendered package: its name, its C1 directory, and every file it installs.

    Attributes:
        name: The Debian package name.
        directory: `hosts/<host>` or `packages/<pkg>`, relative to `--out`.
        files: Each installed path mapped to its bytes and its octal mode.
        links: Each installed symlink's path mapped to its target, relative to its directory.
        depends: The `Depends` entries, in the order the spec lists them.
        replaces: The packages whose files this one may take over. `Conflicts` never joins it:
            dpkg would then run the old package's `prerm remove`, which stops its units.
        description: The package description.
        scripts: Each maintainer script's name, such as `postinst`, mapped to its bytes.
        policies: Each unit given a restart policy, mapped to `manual` or `windowed`.
        legacy: The legacy entries reconcile retires, each with its values rendered.
        handoffs: Each spec's legacy entries paired with the units that spec ships.
        tools: Each pinned upstream binary, by name and then by each architecture whose package
            ships it (`host_tools.py`). A package with tools renders one tree per architecture.
        secrets: Whether the package lists the `secrets-unit` component (`host_outputs.py`).
        credentials: The secret keys `homelab-secrets` writes to `/run/credstore`.
        outputs: Each secret-bearing output, in the shape `secrets.json` carries.
        secrets_inputs_sha256: The hash reconcile compares, set only when `secrets-unit` is.
        activations: Each file whose change reconcile activates, mapped to the action.
        ufw_rules: The ufw rules the package declares, each with its values rendered.
        ufw_legacy: The Ansible-era ufw rules reconcile deletes once replaced.
        libvirt: The networks and nwfilters the package declares, each with the path of its XML.
        users: The system users the package declares, each with its fixed uid.
        lines: The line and block edits the package declares in files dpkg does not overwrite.
        checks: Each check the package expects to report, mapped to its entry (`host_checks.py`).
        retry_reasons: Each service a component gives a reason for, mapped to the key it is
            under (`host_retries.py`).
    """

    name: str
    directory: str
    files: dict[str, tuple[bytes, int]] = field(default_factory=dict)
    links: dict[str, str] = field(default_factory=dict)
    depends: list[str] = field(default_factory=list)
    replaces: list[str] = field(default_factory=list)
    description: str = ""
    scripts: dict[str, bytes] = field(default_factory=dict)
    policies: dict[str, str] = field(default_factory=dict)
    legacy: list[dict[str, str]] = field(default_factory=list)
    handoffs: list[dict] = field(default_factory=list)
    tools: dict[str, dict[str, Pin]] = field(default_factory=dict)
    secrets: bool = False
    credentials: list[str] = field(default_factory=list)
    outputs: list[dict] = field(default_factory=list)
    secrets_inputs_sha256: str | None = None
    activations: dict[str, str] = field(default_factory=dict)
    ufw_rules: list[dict] = field(default_factory=list)
    ufw_legacy: list[dict] = field(default_factory=list)
    libvirt: dict[str, list[dict]] = field(
        default_factory=lambda: {"networks": [], "nwfilters": []}
    )
    users: list[dict] = field(default_factory=list)
    lines: list[dict] = field(default_factory=list)
    checks: dict[str, Check] = field(default_factory=dict)
    retry_reasons: dict[str, str] = field(default_factory=dict)

    def units(self) -> list[str]:
        """The unit files the package installs under `/usr/lib/systemd/system/`, by name.

        A drop-in and an enable link sit one directory deeper, so neither is listed.
        """
        return sorted(
            PurePosixPath(dst).name
            for dst in self.files
            if PurePosixPath(dst).parent == UNIT_DIR and dst.endswith(UNIT_SUFFIXES)
        )

    def dropin_targets(self) -> list[str]:
        """The units, of any package, that this package installs a homelab drop-in for."""
        return sorted(
            path.parent.name.removesuffix(".d")
            for path in map(PurePosixPath, self.files)
            if path.parent.parent == UNIT_DIR and path.name == DROPIN
        )

    def enable_links(self) -> list[str]:
        """The units whose enable link, under `<target>.wants/`, the package installs.

        A secret-bearing output's symlink (`host_outputs.py`) is a link too, and no unit.
        """
        return sorted(
            {
                PurePosixPath(dst).name
                for dst in self.links
                if PurePosixPath(dst).parent.parent == UNIT_DIR
                and PurePosixPath(dst).parent.name.endswith(".wants")
            }
        )

    def spec_units(self) -> set[str]:
        """Every unit the package ships a file or a drop-in for so far.

        A bare enable link does not count: `homelab-updater.timer`'s arms another package's unit.
        """
        return {*self.units(), *self.dropin_targets()}

    def add_handoff(self, units_before: set[str], legacy_before: int) -> None:
        """Pair what one spec added to the package: its legacy entries and its units.

        Args:
            units_before: `spec_units()` from before the spec rendered. A unit an earlier spec
                already shipped is not this spec's.
            legacy_before: The length of `legacy` from before the spec rendered.
        """
        units = sorted(self.spec_units() - units_before)
        legacy = self.legacy[legacy_before:]
        if units and legacy:
            self.handoffs.append({"units": units, "legacy": legacy})

    def nfpm_spec(self, arch: str = "all") -> str:
        """The `nfpm.yaml` the builder runs `nfpm package` on, from the package directory.

        Args:
            arch: The Debian architecture. A package with tools passes each of `ARCHES`.
        """
        contents = {
            dst: {"src": f"root{dst}", "dst": dst, "file_info": {"mode": mode}}
            for dst, (_, mode) in self.files.items()
        }
        # The binary is absent from the render. The builder puts it at `src` before nfpm runs.
        contents |= {
            tool_path(tool): {
                "src": f"root{tool_path(tool)}",
                "dst": tool_path(tool),
                "file_info": {"mode": 0o755},
            }
            for tool, arches in self.tools.items()
            if arch in arches
        }
        # nfpm reads a symlink entry's `src` as the link's target.
        contents |= {
            dst: {"src": target, "dst": dst, "type": "symlink"}
            for dst, target in self.links.items()
        }
        spec = {
            "name": self.name,
            "arch": arch,
            "platform": "linux",
            "version": VERSION_FIELD,
            # nfpm's default, `semver`, would build `0.<count>+g<sha>` as `0.<count>.0+g<sha>`.
            "version_schema": "none",
            # nfpm's default, gzip, takes four times as long over homelab-tools' binaries.
            "deb": {"compression": "zstd"},
            "maintainer": "homelab",
            "description": self.description or self.name,
            "depends": self.depends,
            "contents": [contents[dst] for dst in sorted(contents)],
        }
        if self.replaces:
            spec["replaces"] = self.replaces
        if self.scripts:
            spec["scripts"] = {
                MAINTAINER_SCRIPTS[name]: f"scripts/{name}"
                for name in sorted(self.scripts)
            }
        return dump(spec)
