"""The round trip: build each placeholder directory and its stub twin with `flux build`, then compare.

`shadow_diff.py roundtrip` renders each tag twice into one directory, in C1's layout:
`DIR/placeholder/` as Flux receives it, and `DIR/stub/` with each secret as its stub. For every
directory under `cluster/` it writes two throwaway Flux Kustomizations under
`DIR/kustomizations/` that differ only in `postBuild`, and runs `flux build kustomization <dir>
--dry-run --kustomization-file <file> --path <dir>` once per side:

- **Placeholder side.** The file carries every key's stub inline in `postBuild.substitute`, and
  the command adds `--strict-substitute`.
- **Stub side.** The file has no `postBuild`, so nothing is substituted.

A directory that does not substitute has no `postBuild` on either side, so `compare_sides`
builds it once when the two renders wrote the same bytes.

Which directories substitute comes from the render's own key sets
(`placeholders.PlaceholderRender.key_sets`), never from the output. `flux build` runs the
controller's own `SubstituteVariables` per resource and serialises both sides with the same
code, so the outputs compare byte for byte, and the report names the first object that
differs. It prints no file content: every value on either side is a stub.

A stub is a plain-safe string, so the comparison cannot show a use whose YAML type
substitution changes. `retyped` finds those in Python. The pinned CLI drops the template's
quotes around a substituted value, so a value such as `0123` changes type where it stands
alone in a field. The standalone-value guard covers a key that the placeholder render found
standing alone under any rendered tag. `retyped` puts `0123` in the place of every other key
and reads each document as Flux does (`flux_substitution.breakages`), so a finding marks a
standalone use the renderer's detection missed. `flux_probe` holds that reading to the CLI.

One thing is left out of the comparison, counted, and nothing else: a role's
`render_sops_manifests` files, which are in neither build. Placeholder mode emits no document
for them, and `render_sides` drops the same files from the stub render. The report counts the
documents it dropped there, and fails unless the count equals the number of entries in the
tags it built, so an entry that hides more than its one Secret cannot read as clean. Every
requested tag is built: placeholder mode skips none.

`roundtrip` needs the pinned flux CLI. Where `flux` is not on `PATH`, it refuses and never
reports a pass. `docs/deploy/homelab-render.md` is the operator's page.
"""

import shutil
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from renderer.renderer_lib.manifest_yaml import dump

from lib import yaml_fast
from lib.json_types import as_object
from lib.exit_codes import SHADOW_DIFFERENT, SHADOW_OK
from lib.repo_paths import K8S_ROLES
from lib.tag_kinds import DEFERRED
from renderer.renderer_lib.cluster import (
    RenderedTag,
    attach_vendored,
    render_tag,
    write_cluster,
)
from renderer.renderer_lib.flux_substitution import breakages
from renderer.renderer_lib.placeholders import (
    PlaceholderRender,
    exclude_sops_manifests,
    references,
    render_placeholders,
    sops_manifests,
    strings,
    substitution_disabled,
)

PLACEHOLDER, STUB = "placeholder", "stub"
KUSTOMIZATIONS = "kustomizations"
# One namespace for every throwaway Kustomization: `flux build` stamps the Kustomization's
# name and namespace on each object it builds, so the two sides must share both.
FLUX_NAMESPACE = "flux-system"
BUILD_TIMEOUT_SECONDS = 120

# The `run` callable `build` takes: the subprocess call, or a test's stand-in for it.
Runner = Callable[..., subprocess.CompletedProcess]


class FluxMissing(RuntimeError):
    """No `flux` on `PATH`, so no round trip can run, and none may report a pass."""


def find_flux() -> str:
    """The path of the `flux` binary on `PATH`.

    Raises:
        FluxMissing: There is none.
    """
    path = shutil.which("flux")
    if path is None:
        raise FluxMissing(
            "no flux CLI on PATH. The flux component of the daniel-box and daniel-server "
            "host packages ships the pinned CLI as /usr/bin/flux, and CI installs the same "
            "pin; the round trip reports no pass without one"
        )
    return path


def kustomization_file(name: str, substitute: Mapping[str, str] | None) -> str:
    """A throwaway Flux Kustomization `name`, with `postBuild.substitute` only when given."""
    spec: dict = {
        "interval": "30m",
        "path": "./",
        "prune": True,
        "sourceRef": {"kind": "GitRepository", "name": FLUX_NAMESPACE},
    }
    if substitute is not None:
        spec["postBuild"] = {"substitute": dict(sorted(substitute.items()))}
    return dump(
        {
            "apiVersion": "kustomize.toolkit.fluxcd.io/v1",
            "kind": "Kustomization",
            "metadata": {"name": name, "namespace": FLUX_NAMESPACE},
            "spec": spec,
        },
        width=4096,
    )


def build(
    flux: str, name: str, path: Path, kfile: Path, strict: bool, run: Runner
) -> subprocess.CompletedProcess:
    """Run `flux build kustomization` over `path` with the Kustomization in `kfile`."""
    command = [
        flux,
        "build",
        "kustomization",
        name,
        "--path",
        str(path),
        "--kustomization-file",
        str(kfile),
        "--dry-run",
    ]
    if strict:
        command.append("--strict-substitute")
    return run(
        command,
        capture_output=True,
        text=True,
        timeout=BUILD_TIMEOUT_SECONDS,
        check=False,
    )


def documents(output: str) -> list[str]:
    """The YAML documents of a `flux build` output, as text, empty ones dropped."""
    docs, current = [], []
    for line in output.splitlines(keepends=True):
        if line.rstrip("\n") == "---":
            docs.append("".join(current))
            current = []
        else:
            current.append(line)
    docs.append("".join(current))
    return [d for d in docs if d.strip()]


def object_name(doc: str) -> str:
    """`Kind/namespace/name` of one YAML document, for a report line."""
    try:
        obj = as_object(yaml_fast.safe_load(doc) or {}, "document")
    except yaml.YAMLError:
        return "an unparseable document"
    meta = as_object(obj.get("metadata") or {}, "metadata")
    return f"{obj.get('kind')}/{meta.get('namespace', '')}/{meta.get('name')}"


def first_difference(placeholder: str, stub: str) -> str | None:
    """The first object that differs between two `flux build` outputs, or None if equal."""
    if placeholder == stub:
        return None
    left, right = documents(placeholder), documents(stub)
    for a, b in zip(left, right, strict=False):
        if a != b:
            return f"{object_name(b)} differs"
    if len(left) != len(right):
        return f"{len(left)} objects on the placeholder side, {len(right)} on the stub side"
    return "the outputs differ outside any object"


# A value Flux publishes as a number where it stands alone in a field.
NUMBER_LIKE = "0123"


@dataclass
class Report:
    """The verdict of a round trip.

    Attributes:
        tags: The tags rendered on both sides.
        directories: Every directory compared.
        substituting: The directories built with `postBuild`.
        objects: The objects the stub side built, summed over the directories.
        differences: One line per directory whose two builds differ or fail, then one per
            object `retyped` found.
        sops_entries: The `render_sops_manifests` entries of the tags built.
        sops_documents: The documents the stub render dropped for those entries.
    """

    tags: list[str]
    directories: list[str] = field(default_factory=list)
    substituting: list[str] = field(default_factory=list)
    objects: int = 0
    differences: list[str] = field(default_factory=list)
    sops_entries: int = 0
    sops_documents: int = 0

    def lines(self) -> list[str]:
        deferred = sum(d.endswith(DEFERRED.suffix) for d in self.directories)
        lines = list(self.differences)
        if self.sops_documents != self.sops_entries:
            lines.append(
                f"roundtrip: dropped {self.sops_documents} documents for "
                f"{self.sops_entries} render_sops_manifests entries; each entry is one "
                "document"
            )
        lines.append(
            f"roundtrip: {len(self.tags)} tags, {deferred} deferred directories, "
            f"{len(self.substituting)} substituting, {self.objects} objects, "
            f"{len(self.differences)} differences, {self.sops_documents} documents in "
            "render_sops_manifests"
        )
        return lines

    def exit_code(self) -> int:
        if self.differences or self.sops_documents != self.sops_entries:
            return SHADOW_DIFFERENT
        return SHADOW_OK


@dataclass(frozen=True)
class Sides:
    """The two renders a round trip compares, written under one directory.

    Attributes:
        root: The directory both renders and the throwaway Kustomizations live under.
        placeholder: The placeholder render, whose key sets decide `postBuild`.
        substitute: Each secret mapped to the value the placeholder side substitutes.
        sops_entries: The `render_sops_manifests` entries of the tags.
        sops_documents: The documents the stub render dropped for those entries.
    """

    root: Path
    placeholder: PlaceholderRender
    substitute: dict[str, str]
    sops_entries: int = 0
    sops_documents: int = 0

    def directory(self, side: str, name: str) -> Path:
        return self.root / side / "cluster" / name


def render_sides(
    root: Path,
    tags: list[str],
    stubs: dict[str, object],
    stub_render: Callable[[str, dict], RenderedTag] = render_tag,
    vendored: Path = K8S_ROLES,
    placeholder_render: Callable[
        [list[str], list[str]], PlaceholderRender
    ] = render_placeholders,
) -> Sides:
    """Render `tags` under `root`, into `placeholder/` and into `stub/`.

    The stub render drops the `render_sops_manifests` files, as placeholder mode does, and
    counts the documents it dropped. `stubs` maps every secret to its stub. `stub_render`
    renders one tag with them, and `placeholder_render` renders the tags in placeholder mode.
    A test passes a `stub_render` that changes the render, or a pair that reuses one render of
    a tag across its tests. `vendored` is the role tree each tag's vendored files are read
    from; a test passes a fixture tree.

    Raises:
        RenderError: A template fails to render.
        RenderRefused: A directory to write already holds files.
    """
    placeholder = placeholder_render(tags, list(stubs))
    renders, entries, documents_dropped = [], 0, 0
    for tag in placeholder.tags:
        names = sops_manifests(tag.tag)
        kept, dropped = exclude_sops_manifests(stub_render(tag.tag, stubs), names)
        renders.append(kept)
        entries += len(names)
        documents_dropped += sum(
            len(documents(text)) for text in dropped.values() if text
        )
    # Both sides carry the vendored files, so `flux build` applies the patches on each.
    write_cluster(
        attach_vendored(placeholder.tags, placeholder.key_sets, vendored),
        root / PLACEHOLDER,
    )
    write_cluster(attach_vendored(renders, roles=vendored), root / STUB)
    substitute = {key: str(stub) for key, stub in stubs.items()}
    return Sides(root, placeholder, substitute, entries, documents_dropped)


def retyped(placeholder: PlaceholderRender) -> list[str]:
    """Each object where Flux would publish `NUMBER_LIKE` changed for a key outside the guard.

    A key is inside the standalone-value guard when it stands alone anywhere in `placeholder`,
    because `secret.py set` then refuses a value such as `NUMBER_LIKE` for it.
    """
    guarded = frozenset().union(*placeholder.standalone.values())
    found = []
    for tag in placeholder.tags:
        for name, files in tag.directories().items():
            free = placeholder.key_sets[name] - guarded
            docs = [doc for text in files.values() for doc in documents(text)]
            for doc in docs if free else []:
                if substitution_disabled(doc):
                    continue
                obj = yaml_fast.safe_load(doc)
                held = {key for text in strings(obj) for key in references(text)}
                keys = [
                    key
                    for key in sorted(held & free)
                    if breakages(obj, key, NUMBER_LIKE) != []
                ]
                if keys:
                    found.append(
                        f"{name}: {object_name(doc)} changes {NUMBER_LIKE} for "
                        f"{', '.join(keys)}, which the standalone-value guard does not cover"
                    )
    return found


def _same_files(one: Path, other: Path) -> bool:
    """Whether two directories hold the same files with the same bytes."""
    held = [
        {p.relative_to(d): p.read_bytes() for p in d.rglob("*") if p.is_file()}
        for d in (one, other)
    ]
    return held[0] == held[1]


def compare_sides(sides: Sides, flux: str, run: Runner = subprocess.run) -> Report:
    """Build every directory of both renders and compare, then add what `retyped` finds.

    Args:
        sides: The renders, from `render_sides`.
        flux: The flux binary.
        run: The subprocess call; a test passes a stand-in.
    """
    report = Report(
        [tag.tag for tag in sides.placeholder.tags],
        sops_entries=sides.sops_entries,
        sops_documents=sides.sops_documents,
    )
    kdir = sides.root / KUSTOMIZATIONS
    kdir.mkdir(parents=True, exist_ok=True)
    for name, keys in sorted(sides.placeholder.key_sets.items()):
        report.directories.append(name)
        if keys:
            report.substituting.append(name)
        placeholder, stub = (sides.directory(s, name) for s in (PLACEHOLDER, STUB))
        once = not keys and _same_files(placeholder, stub)
        outputs = {}
        for side in (STUB,) if once else (PLACEHOLDER, STUB):
            substitutes = side == PLACEHOLDER and bool(keys)
            kfile = kdir / f"{name}.{side}.yaml"
            kfile.write_text(
                kustomization_file(name, sides.substitute if substitutes else None)
            )
            path = sides.directory(side, name)
            result = build(flux, name, path, kfile, substitutes, run)
            if result.returncode != 0:
                tail = " ".join(result.stderr.strip().splitlines()[-3:])
                report.differences.append(
                    f"{name}: flux build failed on the {side} side "
                    f"(exit {result.returncode}): {tail}"
                )
                break
            outputs[side] = result.stdout
        else:
            report.objects += len(documents(outputs[STUB]))
            difference = first_difference(
                outputs.get(PLACEHOLDER, outputs[STUB]), outputs[STUB]
            )
            if difference:
                report.differences.append(f"{name}: {difference}")
    report.differences += retyped(sides.placeholder)
    return report
