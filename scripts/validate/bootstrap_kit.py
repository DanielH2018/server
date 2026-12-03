#!/usr/bin/env python3
"""Stock the break-glass kit that `hosts/bootstrap-host.sh --offline` reads, and check its stamp.

The kit is the offline bootstrap files of `docs/recovery/break-glass.md`, item 8. The operator
holds it, so a stamp is the only way the tree can tell whether it still matches:

  stock <new-kit-dir> — fill a new or empty directory for amd64 and arm64 from this checkout:
                        the pinned install.sh, nfpm and uv archives, the k3s release binaries
                        with their checksum lists, homelab-tools' pinned binaries in
                        tools-cache/, and uv's package cache and interpreters. It writes the
                        kit's stamp last, then the same stamp to secrets/bootstrap_kit.stamp.
                        Commit that file.
  check               — exit 0 when secrets/bootstrap_kit.stamp matches this checkout, or name
                        each entry that moved and exit 1. The nightly sweep runs it. No pull
                        request's CI does, because a uv.lock bump would turn every one red
                        until the operator stocked a new kit.

The stamp holds one `<key> <value>` line per thing the kit copies: uv.lock's sha256,
`host_python_version`, `K3S_VERSION`, the sha256 of homelab-tools' `tools` and `tools_on`
blocks (`tools_block`), and the sha256 pin of each file `kit_pins` names on each architecture. `bootstrap-host.sh --offline` computes the lines for its own architecture and
refuses a kit whose stamp differs. A `commit` line names the commit the kit was stocked from,
and neither comparison reads it.

Run from a clean checkout of master: the kit takes uv.lock from the working tree and the
commit from HEAD.

Exit codes: 0 stocked, or the recorded stamp matches; 1 the recorded stamp is missing or
moved, or a fetch, check or build of the kit failed; 64 a usage error, including a `stock`
directory that is not empty.
"""

import argparse
import hashlib
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from collections.abc import Callable, Sequence
from pathlib import Path

from lib import host_modules
from lib.cli_help import ArgumentParser, error
from lib.exit_codes import (
    USAGE_ERROR,
    FAILED,
    OK,
)
from lib.git import git_stdout
from lib.repo_paths import REPO
from validate.host_packages import fetch_tools
from validate.validate_lib.bootstrap_plan import SCRIPT, kit_pins, script_value
from validate.validate_lib.host_container import CaseFailed, expect
from validate.validate_lib.host_fixtures import run_logged

import homelab_tool_fetch

ARCHES = ("amd64", "arm64")
MACHINES = {"amd64": "x86_64", "arm64": "aarch64"}
# The newest glibc uv's --python-platform names. The hosts run 2.43, and an older tag still
# selects the wheel a host picks while no locked wheel needs a glibc past 2.40.
WHEEL_PLATFORM = "manylinux_2_40"
K3S_RELEASE = "https://github.com/k3s-io/k3s/releases/download/{version}/{name}"
KIT_STAMP = script_value(SCRIPT.read_text(), "KIT_STAMP")
REFRESH_COMMAND = script_value(SCRIPT.read_text(), "KIT_REFRESH")
RECORD = REPO / "secrets" / "bootstrap_kit.stamp"
TOOLS_SPEC = "hosts/packages/homelab-tools/package.yml"
HEADER = (
    "# The break-glass kit's stamp, written by `scripts/validate/bootstrap_kit.py stock`.\n"
    "# hosts/bootstrap-host.sh --offline and `bootstrap_kit.py check` compare it with a checkout.\n"
)

# (script, kit, arch, downloads): put the k3s binary for `arch` and its checksum list in the kit.
PlaceK3s = Callable[[str, Path, str, Path], None]


def host_python_version(tree: Path) -> str:
    """The `host_python_version` pin of the checkout at `tree`, read as the script reads it.

    Raises:
        CaseFailed: estate/vars.yml holds no `host_python_version: "x.y.z"` line.
    """
    pin_file = tree / "estate/vars.yml"
    found = re.search(
        r'^host_python_version: "(.*)"$', pin_file.read_text(), re.MULTILINE
    )
    expect(found is not None, f"{pin_file} sets no host_python_version")
    return found[1] if found else ""


def tools_block(spec: str) -> str:
    """The lines of homelab-tools' package.yml under a top-level `tools` or `tools_on` key.

    The script's awk takes the same lines, `/^[^ #]/ { keep = ($0 ~ /^tools(_on)?:/) } keep`,
    so the two digests agree.
    """
    keep, block = False, []
    for line in spec.splitlines():
        if line[:1] not in ("", " ", "#"):
            keep = re.match(r"tools(_on)?:", line) is not None
        if keep:
            block.append(line + "\n")
    return "".join(block)


def stamp(
    script: str, lock: bytes, python: str, tools: str, arches: Sequence[str]
) -> dict[str, str]:
    """The stamp entries of a kit stocked for `arches`.

    Args:
        script: bootstrap-host.sh, whose pins the kit copies.
        lock: uv.lock, whose wheels the kit's uv cache holds.
        python: `host_python_version`, the interpreter in the kit's uv-python.
        tools: homelab-tools' package.yml, whose pinned binaries the kit's tools-cache holds.
        arches: The architectures the kit holds files for.
    """
    entries = {
        "uv.lock": hashlib.sha256(lock).hexdigest(),
        "host_python_version": python,
        "homelab-tools": hashlib.sha256(tools_block(tools).encode()).hexdigest(),
        "k3s_version": script_value(script, "K3S_VERSION"),
    }
    for arch in arches:
        entries |= {
            name: sha256 for name, (_, sha256) in kit_pins(script, arch).items()
        }
    return entries


def tree_stamp(tree: Path, arches: Sequence[str] = ARCHES) -> dict[str, str]:
    """The stamp entries of a kit stocked for `arches` from the checkout at `tree`."""
    return stamp(
        (tree / SCRIPT.relative_to(REPO)).read_text(),
        (tree / "uv.lock").read_bytes(),
        host_python_version(tree),
        (tree / TOOLS_SPEC).read_text(),
        arches,
    )


def stamp_text(entries: dict[str, str], commit: str) -> str:
    """The stamp file: HEADER, the `commit` line, then one line per entry."""
    lines = [f"commit {commit}"] + [f"{k} {v}" for k, v in sorted(entries.items())]
    return HEADER + "\n".join(lines) + "\n"


def read_stamp(text: str) -> dict[str, str]:
    """The `<key> <value>` lines of a stamp file, by key, without its comments."""
    pairs = (line.split(maxsplit=1) for line in text.splitlines())
    return {p[0]: p[1] for p in pairs if len(p) == 2 and not p[0].startswith("#")}


def moved(recorded: dict[str, str], current: dict[str, str]) -> list[str]:
    """Each key of `current` whose value `recorded` lacks or differs from."""
    return [key for key, value in current.items() if recorded.get(key) != value]


def download(
    url: str,
    sha256: str,
    dest: Path,
    cache: Path,
    opener: Callable[..., object] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Copy the file `url` names to `dest`, through the tool fetch's retry window.

    Raises:
        CaseFailed: The download stayed unavailable, or its digest differs from `sha256`.
    """
    pin = {"url": url, "sha256": sha256}
    try:
        path = homelab_tool_fetch.download_tool(pin, cache, opener, sleep)
    except homelab_tool_fetch.Failure as exc:
        raise CaseFailed(str(exc)) from exc
    shutil.copyfile(path, dest)


def stock_pins(
    script: str,
    kit: Path,
    downloads: Path,
    arches: Sequence[str],
    fetch: Callable[[str, str, Path, Path], None] = download,
) -> None:
    """Put each file the script pins on each of `arches` into the kit, caching in `downloads`."""
    for arch in arches:
        for name, (url, sha256) in kit_pins(script, arch).items():
            fetch(url, sha256, kit / name, downloads)


def _read_url(url: str) -> str:
    with urllib.request.urlopen(url, timeout=60) as response:
        return response.read().decode()


def release_k3s(
    script: str,
    kit: Path,
    arch: str,
    downloads: Path,
    read: Callable[[str], str] = _read_url,
    fetch: Callable[[str, str, Path, Path], None] = download,
) -> None:
    """Put the k3s release binary for `arch` and the release's checksum list into the kit.

    The binary is checked against the list before it is written, as the script checks it.

    Raises:
        CaseFailed: The list names no binary for `arch`, or the binary differs from it.
    """
    version = script_value(script, "K3S_VERSION")
    binary = "k3s" if arch == "amd64" else f"k3s-{arch}"
    sums = f"sha256sum-{arch}.txt"
    listed = read(K3S_RELEASE.format(version=version, name=sums))
    want = next(
        (f[0] for f in map(str.split, listed.splitlines()) if f[1:] == [binary]), None
    )
    expect(want is not None, f"{sums} of k3s {version} lists no {binary}")
    fetch(
        K3S_RELEASE.format(version=version, name=binary),
        want or "",
        kit / binary,
        downloads,
    )
    (kit / sums).write_text(listed)


def stock_uv_cache(
    clone: Path,
    kit: Path,
    uv: str,
    work: Path,
    arches: Sequence[str],
    run: Callable[..., object] = run_logged,
) -> None:
    """Fill the kit's uv cache and interpreters with what the script's `uv run --offline` reads.

    Each architecture's sync names its platform, so one machine fills the cache with the wheels
    of both. The sync takes the project's dependencies alone, as the script's own `uv run`
    does, because a group's source-only package cannot be built for another architecture.
    """
    python = host_python_version(clone)
    env = {k: v for k, v in os.environ.items() if not k.startswith("UV_")}
    env.pop("VIRTUAL_ENV", None)
    env |= {
        "UV_CACHE_DIR": str(kit / "uv-cache"),
        "UV_PYTHON_INSTALL_DIR": str(kit / "uv-python"),
    }
    host = f"cpython-{python}-linux-{platform.machine()}-gnu"
    for arch in arches:
        machine = MACHINES[arch]
        # A venv left from an earlier run would satisfy the sync with nothing written to the cache.
        venv = work / f"bootstrap-venv-{arch}"
        shutil.rmtree(venv, ignore_errors=True)
        interpreter = f"cpython-{python}-linux-{machine}-gnu"
        run([uv, "python", "install", "--no-bin", interpreter], env=env, check=True)
        run(
            [uv, "sync", "--frozen", "--no-default-groups", "--python", host]
            + ["--python-platform", f"{machine}-{WHEEL_PLATFORM}"]
            + ["--no-python-downloads"],
            cwd=clone,
            env=env | {"UV_PROJECT_ENVIRONMENT": str(venv)},
            check=True,
        )


def _host_uv(script: str, kit: Path, work: Path) -> str:
    """The pinned uv for this machine, unpacked from the kit's archive into `work`."""
    arch = next(a for a, m in MACHINES.items() if m == platform.machine())
    name = next(n for n in kit_pins(script, arch) if n.startswith("uv-"))
    with tarfile.open(kit / name) as archive:
        member = next(m for m in archive.getmembers() if m.name.endswith("/uv"))
        archive.extract(member, work / "bootstrap-uv", filter="data")
    return str(work / "bootstrap-uv" / member.name)


def stock(
    kit: Path,
    clone: Path,
    work: Path,
    arches: Sequence[str],
    downloads: Path,
    place_k3s: PlaceK3s,
) -> None:
    """Fill `kit` for each of `arches` from the checkout at `clone`, writing its stamp last.

    Raises:
        CaseFailed: A download stayed unavailable or differs from its pin, or a homelab-tools
            pin did not verify.
        subprocess.CalledProcessError: The render or a uv command failed.
    """
    script = (clone / SCRIPT.relative_to(REPO)).read_text()
    stock_pins(script, kit, downloads, arches)
    for arch in arches:
        place_k3s(script, kit, arch, downloads)
    # The clone's own render, so the cache holds exactly the pins the script's render reads.
    tools = work / "bootstrap-render"
    shutil.rmtree(tools, ignore_errors=True)
    run_logged(
        [sys.executable, "scripts/validate/host_packages.py", "render"]
        + ["--tree", ".", "--out", str(tools)],
        cwd=clone,
        check=True,
        stdout=subprocess.DEVNULL,
    )
    problems = fetch_tools(tools, kit / "tools-cache")
    expect(not problems, "; ".join(problems))
    stock_uv_cache(clone, kit, _host_uv(script, kit, work), work, arches)
    commit = git_stdout("rev-parse", "HEAD", cwd=clone).strip()
    (kit / KIT_STAMP).write_text(stamp_text(tree_stamp(clone, arches), commit))


def cmd_stock(kit: Path, record: Path, tree: Path) -> int:
    if kit.exists() and (not kit.is_dir() or any(kit.iterdir())):
        error(
            f"{kit} is not an empty directory; name a new one, so nothing in it is lost"
        )
        return USAGE_ERROR
    kit.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="bootstrap-kit-"))
    try:
        stock(kit, tree, work, ARCHES, work / "downloads", release_k3s)
    except (CaseFailed, OSError, subprocess.CalledProcessError) as exc:
        print(f"stock: {kit} is incomplete and holds no stamp: {exc}", file=sys.stderr)
        return FAILED
    finally:
        shutil.rmtree(work, ignore_errors=True)
    shutil.copyfile(kit / KIT_STAMP, record)
    print(f"stock: {kit} holds {' and '.join(ARCHES)}; commit {record}")
    return OK


def cmd_check(record: Path, tree: Path) -> int:
    recorded = read_stamp(record.read_text()) if record.is_file() else {}
    current = tree_stamp(tree)
    drift = moved(recorded, current)
    if not recorded:
        print(f"{record.name} records no kit; stock one with `{REFRESH_COMMAND}`")
        return FAILED
    if drift:
        print(
            f"the kit {record.name} records does not match this checkout at "
            f"{', '.join(drift)}; stock a new kit with `{REFRESH_COMMAND}`"
        )
        return FAILED
    print(
        f"the kit {record.name} records matches this checkout: {len(current)} entries"
    )
    return OK


def build_parser() -> ArgumentParser:
    p = ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = p.add_subparsers(dest="cmd", required=True)
    stock_cmd = sub.add_parser("stock", help="stock a new kit for amd64 and arm64")
    stock_cmd.add_argument("kit", type=Path, help="a new or empty directory")
    sub.add_parser("check", help=f"exit 1 when {RECORD.name} no longer matches")
    return p


def main(
    argv: Sequence[str] | None = None, record: Path = RECORD, tree: Path = REPO
) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == "stock":
        return cmd_stock(args.kit, record, tree)
    return cmd_check(record, tree)


if __name__ == "__main__":
    sys.exit(main())
