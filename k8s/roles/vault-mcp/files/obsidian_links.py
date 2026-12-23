"""How a vault note's links resolve, and how they are rewritten when a note moves.

`LinkIndex` resolves a link target the way Obsidian does. `NoteMove` uses two indexes, one
before a move and one after it, to find each link the move breaks and write a target that
resolves to the same note again. vault_notes.py owns which notes are visible and reads and
writes the files; this module only works on paths and text.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterable
from pathlib import PurePosixPath
from urllib.parse import quote, unquote

NOTE_SUFFIX = ".md"

# Inside a table Obsidian escapes the alias pipe as `\|`; that backslash is not in the target.
WIKILINK = re.compile(r"!?\[\[([^\]|#^]*?)(?:[#^][^\]|]*)?(?:\\?\|[^\]]*)?\]\]")
MDLINK = re.compile(r"!?\[[^\]]*\]\(<?([^)<>\s]+)>?(?:\s+\"[^\"]*\")?\)")
FENCE = re.compile(r"^(```|~~~).*?^\1", re.MULTILINE | re.DOTALL)
FRONTMATTER = re.compile(r"\A---[ \t]*\n(.*?\n)?---[ \t]*(?:\n|\Z)", re.DOTALL)
_BOM = "﻿"


def body_start(text: str) -> int:
    """The offset where a note's body starts, after its BOM and frontmatter."""
    bom = len(text) - len(text.removeprefix(_BOM))
    match = FRONTMATTER.match(text[bom:])
    return bom + match.end() if match else bom


class LinkIndex:
    """Resolves a link target the way Obsidian does, over the notes whose paths it holds.

    A target opening with `/` is vault-absolute, and one opening with `./` or `../` is relative
    to the linking note's folder. Any other target with a folder is vault-absolute first, else
    the note with the shortest path ending in it. A bare name resolves to the note of that
    name in the linking note's folder, else the one with the shortest path. Matching ignores
    case and the `.md` suffix.
    """

    def __init__(self, paths: Iterable[str]) -> None:
        self._by_path: dict[str, str] = {}
        self._by_stem: dict[str, list[str]] = {}
        for path in paths:
            self._by_path[path[: -len(NOTE_SUFFIX)].casefold()] = path
            self._by_stem.setdefault(PurePosixPath(path).stem.casefold(), []).append(
                path
            )

    def resolve(self, target: str, source: str) -> str | None:
        stem = (
            target[: -len(NOTE_SUFFIX)]
            if target.casefold().endswith(NOTE_SUFFIX)
            else target
        )
        folder = PurePosixPath(source).parent
        if stem.startswith("/"):
            key = posixpath.normpath(stem.lstrip("/")).casefold()
            return self._by_path.get(key)
        if stem.startswith(("./", "../")):
            joined = posixpath.normpath((folder / stem).as_posix())
            return self._by_path.get(joined.casefold())
        if "/" in stem:
            key = posixpath.normpath(stem).casefold()
            if key in self._by_path:
                return self._by_path[key]
            suffixed = [p for k, p in self._by_path.items() if k.endswith("/" + key)]
            return min(suffixed, key=_shortest_first, default=None)
        candidates = self._by_stem.get(stem.casefold(), [])
        same_folder = [c for c in candidates if PurePosixPath(c).parent == folder]
        if same_folder:
            return same_folder[0]
        return min(candidates, key=_shortest_first, default=None)


def _shortest_first(path: str) -> tuple[int, str]:
    return path.count("/"), path


class NoteMove:
    """One note move: where every visible note sits after it, and its links before and after.

    Args:
        after: each visible note's path before the move, mapped to its path after it.
    """

    def __init__(self, after: dict[str, str]) -> None:
        self.after = after
        self._before = LinkIndex(after)
        self._moved = LinkIndex(after.values())

    def broken(self, target: str, source: str) -> str | None:
        """The note a link must point to again, or None when the move leaves it resolving."""
        was = self._before.resolve(target, source)
        if was is None:
            return None
        want = self.after[was]
        return None if self._moved.resolve(target, self.after[source]) == want else want

    def relink(self, text: str, source: str) -> str:
        """`text` of the note at `source`, each body link the move broke rewritten.

        Links in frontmatter and in code fences are left as written.
        """
        start = body_start(text)
        fences = [m.span() for m in FENCE.finditer(text, start)]
        edits = []
        for m in WIKILINK.finditer(text, start):
            target = m.group(1).strip()
            want = target and self.broken(target, source)
            if want:
                edits.append((m.span(1), self._target(want, target, source)))
        for m in MDLINK.finditer(text, start):
            url = m.group(1)
            before, sep, anchor = url.partition("#")
            target = unquote(before)
            want = ":" not in url and target and self.broken(target, source)
            if want:
                new = quote(self._target(want, target, source), safe="/")
                edits.append((m.span(1), new + sep + anchor))
        for (a, b), new in sorted(edits, reverse=True):
            if not any(f <= a < g for f, g in fences):
                text = text[:a] + new + text[b:]
        return text

    def _target(self, want: str, written: str, source: str) -> str:
        """A link target in the style of `written` that resolves to `want` after the move."""
        moved_source = self.after[source]
        stem = want[: -len(NOTE_SUFFIX)]
        suffix = NOTE_SUFFIX if written.casefold().endswith(NOTE_SUFFIX) else ""
        if written.startswith(("./", "../")):
            rel = posixpath.relpath(stem, PurePosixPath(moved_source).parent.as_posix())
            styles = [rel if rel.startswith("../") else "./" + rel]
        elif written.startswith("/"):
            styles = []
        elif "/" in written:
            styles = [stem]
        else:
            styles = [PurePosixPath(stem).name, stem]
        for style in styles:
            if self._moved.resolve(style + suffix, moved_source) == want:
                return style + suffix
        return "/" + stem + suffix
