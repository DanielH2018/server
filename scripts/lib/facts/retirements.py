"""Retirement manifests: the names a multi-PR migration retires, and what still names them.

``lint.vanished_advice`` finds the names one branch removed. A migration that lands as many
PRs needs the same list held across branches, because no slice can delete a name that another
slice still calls. The migration declares the names once, in a tracked
``<migration>.retirements.yml`` beside its plan, and ``census`` counts the references left to
each. ``repo_guards.py`` prints the counts as advice while the slices land. Once the manifest
reads ``landed: true``, ``test_facts_retirements.py`` fails while any reference remains.

A manifest::

    milestone: Widgets go
    landed: false
    landed_by: 42
    retires:
      - old-widget
      - widget_shim
"""

import re
from dataclasses import dataclass
from pathlib import Path

from lib import yaml_fast
from lib.facts.citations import GENERATED_BLOCK, mask_history, tracked_files
from lib.repo_paths import CRON_STAGED

MANIFEST_SUFFIX = ".retirements.yml"
# An ADR or an archived plan records the tree as it was and names a retired name for good.
# A path the docs-refresh cron stages is regenerated from the tree, so it follows on its own.
UNSEARCHED = ("docs/adr/", "docs/archive/", *CRON_STAGED)


@dataclass(frozen=True)
class Manifest:
    """One migration's retirement list.

    Attributes:
        path: the manifest's repo-relative path.
        milestone: the title of the migration's milestone.
        landed: whether the migration's last slice has landed; from then a reference fails.
        landed_by: the issue whose PR is the last slice and sets ``landed``.
        retires: each retired name: a module stem, a variable, a unit, a flag or a file stem.
    """

    path: str
    milestone: str
    landed: bool
    landed_by: int
    retires: tuple[str, ...]

    @classmethod
    def parse(cls, path: str, text: str) -> "Manifest":
        """The manifest ``text`` holds.

        Raises:
            ValueError: a key is missing, unknown or of the wrong type, or ``retires`` is
                empty or repeats a name.
        """
        data = yaml_fast.safe_load(text)
        keys = {"milestone", "landed", "landed_by", "retires"}
        if not isinstance(data, dict) or data.keys() != keys:
            raise ValueError(
                f"{path}: a manifest holds exactly the keys {sorted(keys)}"
            )
        milestone, landed, landed_by, retires = (
            data["milestone"],
            data["landed"],
            data["landed_by"],
            data["retires"],
        )
        if not isinstance(milestone, str) or not milestone:
            raise ValueError(f"{path}: `milestone` is the milestone's title")
        if not isinstance(landed, bool):
            raise ValueError(f"{path}: `landed` is true or false")
        if isinstance(landed_by, bool) or not isinstance(landed_by, int):
            raise ValueError(f"{path}: `landed_by` is an issue number")
        items = retires if isinstance(retires, list) else []
        names = tuple(name for name in items if isinstance(name, str) and name)
        if not names or len(names) != len(items) or len(set(names)) != len(names):
            raise ValueError(f"{path}: `retires` lists one or more distinct names")
        return cls(path, milestone, landed, landed_by, names)


@dataclass(frozen=True)
class Remaining:
    """The references left to one manifest's names.

    Attributes:
        manifest: the manifest.
        places: each retired name mapped to every ``path:line`` that names it, and every
            tracked path that holds it. A name with no reference maps to an empty list.
    """

    manifest: Manifest
    places: dict[str, list[str]]

    @property
    def total(self) -> int:
        return sum(len(found) for found in self.places.values())


def _pattern(names: tuple[str, ...]) -> re.Pattern[str]:
    # A longer name that contains a retired one, such as `old-widgets`, is no use of it.
    alternatives = "|".join(
        re.escape(name) for name in sorted(names, key=len, reverse=True)
    )
    return re.compile(rf"(?<![\w-])(?:{alternatives})(?![\w-])")


def _prose(rel: str, text: str) -> str:
    """The lines of ``text`` that can name a live thing, with line breaks kept."""
    if not rel.endswith(".md"):
        return text
    unblocked = GENERATED_BLOCK.sub(lambda m: "\n" * m[0].count("\n"), text)
    return mask_history(unblocked)


def _searched(rel: str) -> bool:
    return not rel.startswith(UNSEARCHED) and not rel.endswith(MANIFEST_SUFFIX)


def _texts(repo: Path, paths: list[str]) -> dict[str, str]:
    texts = {}
    for rel in paths:
        try:
            text = (repo / rel).read_bytes().decode("utf-8", "replace")
        except OSError:
            continue
        if "\0" not in text[:8000]:
            texts[rel] = _prose(rel, text)
    return texts


def census(repo: Path) -> list[Remaining]:
    """The references left to each name of every tracked manifest, in path order.

    A reference is a whole name in a tracked file's text, or in a tracked path. ``UNSEARCHED``,
    a Markdown ``**HISTORY —`` paragraph or bullet, a generated block and the manifests
    themselves are not searched.

    Raises:
        ValueError: a manifest does not parse.
    """
    tracked = tracked_files(repo)
    manifests = [
        Manifest.parse(rel, (repo / rel).read_text(encoding="utf-8"))
        for rel in sorted(tracked)
        if rel.endswith(MANIFEST_SUFFIX)
    ]
    if not manifests:
        return []
    paths = sorted(rel for rel in tracked if _searched(rel))
    texts = _texts(repo, paths)
    out = []
    for manifest in manifests:
        pattern = _pattern(manifest.retires)
        places: dict[str, list[str]] = {name: [] for name in manifest.retires}
        for rel in paths:
            for name in dict.fromkeys(m[0] for m in pattern.finditer(rel)):
                places[name].append(rel)
        for rel, text in texts.items():
            hits = {
                (m[0], text.count("\n", 0, m.start()) + 1): None
                for m in pattern.finditer(text)
            }
            for name, line in hits:
                places[name].append(f"{rel}:{line}")
        out.append(Remaining(manifest, places))
    return out


def retirement_advice(repo: Path) -> str:
    """One line per manifest with references left, giving the count for each name.

    Empty when no manifest has a reference left.
    """
    lines = []
    for left in census(repo):
        if not left.total:
            continue
        m = left.manifest
        state = (
            "landed, so each one fails test_facts_retirements.py"
            if m.landed
            else f"advice until #{m.landed_by} sets `landed: true`"
        )
        counts = ", ".join(
            f"{name} {len(found)}" for name, found in left.places.items()
        )
        lines.append(
            f"retired names: {left.total} references left to what {m.milestone!r} "
            f"retires ({m.path}; {state}): {counts}"
        )
    return "\n".join(lines)
