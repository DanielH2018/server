"""Hash a render tree: the library behind `shadow_diff.py digest`.

`digest_lines` hashes each directory under `cluster/`, and the whole tree. R1's determinism
tests write the same lines with `digest_line` and `directory_digests`.

`docs/deploy/homelab-render.md` is the operator's page.
"""

import hashlib
import os
from pathlib import Path

CLUSTER = "cluster"


class TreeRefused(ValueError):
    """A directory that is not a C1 tree holding at least one file."""


def _files_under(directory: Path) -> list[Path]:
    return sorted(p for p in directory.rglob("*") if p.is_file())


def files_digest(base: Path) -> str:
    """A sha256 over every file under `base`: each relative path and its bytes.

    Paths sort bytewise and each field is length-prefixed, so no line depends on the absolute
    directory or the locale, and no path and content can run together.
    """
    digest = hashlib.sha256()
    entries = sorted(
        (os.fsencode(p.relative_to(base).as_posix()), p) for p in _files_under(base)
    )
    for rel, path in entries:
        data = path.read_bytes()
        for part in (rel, data):
            digest.update(len(part).to_bytes(8, "big"))
            digest.update(part)
    return digest.hexdigest()


def digest_line(name: str, hexdigest: str) -> str:
    """One digest line, the format CI's job summary and `digest` share."""
    return f"{name} sha256:{hexdigest}"


def directory_digests(root: Path) -> dict[str, str]:
    """Each directory under `root/cluster/` mapped to its `files_digest`, in bytewise order.

    A directory's line depends on its own files alone, so a render of some tags gives the same
    lines for those tags as a render of all of them.
    """
    cluster = root / CLUSTER
    dirs = sorted(
        (p for p in cluster.iterdir() if p.is_dir()), key=lambda p: os.fsencode(p.name)
    )
    return {d.name: files_digest(d) for d in dirs}


def digest_lines(root: Path) -> list[str]:
    """`digest`'s output: one line per directory under `root/cluster/`, then `total`.

    Raises:
        TreeRefused: `root` holds no `cluster/` directory with a file in it.
    """
    if not (root / CLUSTER).is_dir() or not _files_under(root / CLUSTER):
        raise TreeRefused(f"{root} holds no {CLUSTER}/ directory with a file in it")
    lines = [digest_line(name, h) for name, h in directory_digests(root).items()]
    return [*lines, digest_line("total", files_digest(root))]
