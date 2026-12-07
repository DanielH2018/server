"""The reads and writes behind vault-mcp's tools, over the markdown vault livesync-cli mirrors.

Every tool goes through one `Vault`, which owns the rule that hides a path from Claude: a path
is hidden when any segment starts with `.`, or when it lies under a configured exclude path.
`Vault.notes` never yields a hidden note, and `Vault.resolve` refuses a hidden path with the
same error as a missing one, so no tool, search result or backlink can name a hidden note.

Two writes only add text: `Vault.create_note` makes a note that did not exist, and
`Vault.append_to_note` adds to the end of one that does. Two change existing text:
`Vault.replace_section` rewrites the text under one heading, and `Vault.move_note` moves a note
and rewrites the links the move breaks. No write deletes a note, and every write edits the file
in place, never through a temporary file under the vault, which livesync-cli would sync.

Stdlib and PyYAML only; vault_server.py is the MCP wiring.
"""

from __future__ import annotations

import logging
import os
import re
import unicodedata
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

import yaml
from yaml.composer import ComposerError

from obsidian_links import (
    FENCE,
    FRONTMATTER,
    MDLINK,
    NOTE_SUFFIX,
    WIKILINK,
    LinkIndex,
    NoteMove,
    body_start,
)

MAX_RESULTS = 100
SNIPPET_CHARS = 160

_log = logging.getLogger(__name__)

_INLINE_TAG = re.compile(r"(?<![\w/#&])#([\w/-]*[^\W\d][\w/-]*)")


class _NoAliasLoader(yaml.BaseLoader):
    """BaseLoader that refuses YAML aliases, which JSON encoding would expand exponentially."""

    def compose_node(self, parent: yaml.Node | None, index: int) -> yaml.Node | None:
        if self.check_event(yaml.AliasEvent):
            raise ComposerError(
                None, None, "aliases are not allowed", self.peek_event().start_mark
            )
        return super().compose_node(parent, index)


class NoteNotFound(LookupError):
    """The path names no visible note or folder: absent, hidden, or outside the vault."""

    def __init__(self, path: str) -> None:
        super().__init__(f"no note or folder at {path!r}")


class WriteRefused(ValueError):
    """A write the vault does not allow; the message says why."""


def _parts(path: str) -> tuple[str, ...]:
    return tuple(p for p in PurePosixPath(path).parts if p not in ("/", "."))


def _folded(parts: Iterable[str]) -> tuple[str, ...]:
    return tuple(unicodedata.normalize("NFC", p).casefold() for p in parts)


def _exclude_entry(entry: str) -> tuple[str, ...]:
    if any(segment in (".", "..") for segment in entry.split("/")):
        raise ValueError(
            f"exclude path {entry!r} has a '.' or '..' segment; "
            "name the folder from the vault root"
        )
    return _folded(_parts(entry))


def exclude_paths_from_env(environ: Mapping[str, str] = os.environ) -> list[str]:
    """The exclude list from `VAULT_MCP_EXCLUDE_PATHS`, one folder a line.

    Unset fails closed: it raises SystemExit, so a pod that lost the variable never starts
    with the operator's folders visible. An empty value is a deliberate empty list, logged.
    """
    value = environ.get("VAULT_MCP_EXCLUDE_PATHS")
    if value is None:
        raise SystemExit(
            "VAULT_MCP_EXCLUDE_PATHS is unset; set it to the folders to hide, "
            "or to an empty string to hide none"
        )
    if not value.strip():
        _log.warning("VAULT_MCP_EXCLUDE_PATHS is empty: no folder is excluded")
    return value.splitlines()


@dataclass(frozen=True)
class Link:
    """One outgoing link: its target as written, and the note it resolves to, if any."""

    target: str
    path: str | None


@dataclass(frozen=True)
class Note:
    """A parsed note. `path` is relative to the vault root, with its `.md` suffix."""

    path: str
    frontmatter: dict
    body: str
    targets: tuple[str, ...]
    tags: frozenset[str]
    modified: float

    @property
    def title(self) -> str:
        return PurePosixPath(self.path).stem


def parse_note(path: str, text: str, modified: float = 0.0) -> Note:
    """Split a note's YAML frontmatter from its body, and read its link targets and tags.

    Frontmatter opens on the first line and closes at the next line that is exactly `---`,
    after an optional BOM. `text` has LF line ends, as text-mode reading gives. It loads with PyYAML's BaseLoader and no
    aliases, so every scalar is a string and the result is always JSON-serialisable.
    Frontmatter that does not parse to a mapping reads as empty.
    """
    text = text.removeprefix("﻿")
    frontmatter: dict = {}
    body = text
    match = FRONTMATTER.match(text)
    if match:
        try:
            loaded = yaml.load(match.group(1) or "", Loader=_NoAliasLoader)
        except yaml.YAMLError:
            loaded = None
        frontmatter = loaded if isinstance(loaded, dict) else {}
        body = text[match.end() :]
    targets = [m.group(1).strip() for m in WIKILINK.finditer(body)]
    targets += [
        unquote(m.group(1).split("#", 1)[0])
        for m in MDLINK.finditer(body)
        if ":" not in m.group(1)
    ]
    return Note(
        path=path,
        frontmatter=frontmatter,
        body=body,
        targets=tuple(t for t in targets if t),
        tags=frozenset(_frontmatter_tags(frontmatter) | _inline_tags(body)),
        modified=modified,
    )


def _frontmatter_tags(frontmatter: dict) -> set[str]:
    raw = frontmatter.get("tags", frontmatter.get("tag", []))
    items = raw if isinstance(raw, list) else re.split(r"[,\s]+", str(raw))
    return {str(t).lstrip("#").casefold() for t in items if str(t).strip("# ")}


def _inline_tags(body: str) -> set[str]:
    return {m.group(1).casefold() for m in _INLINE_TAG.finditer(FENCE.sub("", body))}


def _has_tag(note: Note, tag: str) -> bool:
    want = tag.lstrip("#").casefold()
    return any(t == want or t.startswith(want + "/") for t in note.tags)


def _snippet(body: str, terms: list[str]) -> str:
    folded: list[str] = []
    origin: list[int] = []  # index in `body` of each character of the casefolded body
    for i, char in enumerate(body):
        folded.append(char.casefold())
        origin.extend([i] * len(folded[-1]))
    lowered = "".join(folded)
    hits = [origin[i] for i in (lowered.find(t) for t in terms) if i != -1]
    start = max(0, min(hits) - SNIPPET_CHARS // 4) if hits else 0
    return " ".join(body[start : start + SNIPPET_CHARS].split())


# Characters Obsidian refuses in a file name, or that break a wikilink to it, plus control
# characters. A note named with one fails to sync to a device that refuses it.
_UNSAFE_NAME = re.compile(r'[\\:*?"<>|#^\[\]\x00-\x1f]')


def _note_path(path: str) -> str:
    return path if path.endswith(NOTE_SUFFIX) else path + NOTE_SUFFIX


def _with_newline(text: str) -> str:
    return text if text.endswith("\n") else text + "\n"


def _limit(limit: int) -> int:
    return max(1, min(int(limit), MAX_RESULTS))


@dataclass
class Vault:
    """The vault at `root`, with the folders `exclude_paths` names hidden from every read.

    An exclude path matches by whole path segments, case-insensitively, so `94 Docs/superpowers/`
    hides that folder and everything under it but not a sibling `94 Docs/superpowers-x/`.
    Hidden segments (a leading `.`) are hidden at any depth whatever the list says.
    """

    root: Path
    exclude_paths: Iterable[str] = ()
    _excluded: tuple[tuple[str, ...], ...] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self.root = Path(self.root).resolve()
        self._excluded = tuple(
            parts for parts in map(_exclude_entry, self.exclude_paths) if parts
        )

    def hidden(self, parts: tuple[str, ...]) -> bool:
        """True when a vault-relative path, as segments, is hidden from Claude."""
        if any(p.startswith(".") for p in parts):
            return True
        folded = _folded(parts)
        return any(folded[: len(e)] == e for e in self._excluded)

    def resolve(self, path: str) -> tuple[Path, str]:
        """The absolute path and vault-relative POSIX path a caller's `path` names.

        Raises NoteNotFound for a path that is absent, hidden, climbs out with `..`, holds a
        NUL byte, or resolves through a symlink to somewhere outside the vault or hidden
        inside it.
        """
        parts = self._visible_parts(path)
        full = self.root.joinpath(*parts).resolve()
        if not full.is_relative_to(self.root) or not full.exists():
            raise NoteNotFound(path)
        rel = full.relative_to(self.root).parts
        if self.hidden(rel):
            raise NoteNotFound(path)
        return full, PurePosixPath(*rel).as_posix() if rel else ""

    def _visible_parts(self, path: str) -> tuple[str, ...]:
        """The segments of `path`, or NoteNotFound when they hold NUL, `..` or a hidden path."""
        parts = _parts(path)
        if "\0" in path or ".." in parts or self.hidden(parts):
            raise NoteNotFound(path)
        return parts

    def notes(self, under: str = "") -> Iterator[Note]:
        """Every visible note under the folder `under`, parsed. Symlinks are never followed."""
        base, _ = self.resolve(under)
        for dirpath, dirnames, filenames in os.walk(base):
            here = Path(dirpath)
            rel_dir = here.relative_to(self.root).parts
            dirnames[:] = sorted(
                d
                for d in dirnames
                if not self.hidden((*rel_dir, d)) and not (here / d).is_symlink()
            )
            for name in sorted(filenames):
                full = here / name
                if (
                    not name.endswith(NOTE_SUFFIX)
                    or self.hidden((*rel_dir, name))
                    or full.is_symlink()
                ):
                    continue
                try:
                    text = full.read_text(encoding="utf-8", errors="replace")
                    modified = full.stat().st_mtime
                except FileNotFoundError:
                    continue
                yield parse_note(
                    PurePosixPath(*rel_dir, name).as_posix(), text, modified
                )

    def note(self, path: str) -> Note:
        """The visible note `path` names, with or without its `.md` suffix."""
        path = _note_path(path)
        full, rel = self.resolve(path)
        if not full.is_file():
            raise NoteNotFound(path)
        return parse_note(
            rel,
            full.read_text(encoding="utf-8", errors="replace"),
            full.stat().st_mtime,
        )

    def create_note(self, path: str, text: str) -> dict:
        """Write `text` to a new note at `path`, making its folders. Never overwrites.

        Refuses a hidden path, one outside the vault, a new name Obsidian refuses, a path
        through a symlink, and a segment that differs from an existing entry only by case or
        Unicode form, which a case-insensitive device would merge with it.
        """
        path = _note_path(path)
        full = self._new_note(path)
        try:
            with full.open("x", encoding="utf-8") as f:
                f.write(_with_newline(text) if text else "")
        except FileExistsError:
            raise WriteRefused(
                f"a note already exists at {path!r}; append_to_note adds to it"
            ) from None
        return {"path": full.relative_to(self.root).as_posix()}

    def _new_note(self, path: str) -> Path:
        """The absolute path a new note at `path` may take, with its folders made.

        Raises NoteNotFound for a hidden or escaping path, and WriteRefused for a path through
        a symlink, a name Obsidian refuses, a case-only clash, or an existing note.
        """
        parts = self._visible_parts(path)
        here = self.root
        for segment in parts:
            if here.is_dir():
                folded = _folded((segment,))
                for entry in here.iterdir():
                    if entry.name != segment and _folded((entry.name,)) == folded:
                        raise WriteRefused(
                            f"{path!r} differs from the existing {entry.name!r} only by case"
                        )
            here = here / segment
            if here.is_symlink():
                raise WriteRefused(f"{path!r} passes through a symlink")
            if not here.exists() and _UNSAFE_NAME.search(segment):
                raise WriteRefused(
                    f"{segment!r} holds a character Obsidian refuses in a name"
                )
        full = self.root.joinpath(*parts)
        try:
            full.parent.mkdir(parents=True, exist_ok=True)
        except FileExistsError, NotADirectoryError:
            raise WriteRefused(
                f"a file in {path!r} stands where a folder must"
            ) from None
        if full.exists():
            raise WriteRefused(f"a note already exists at {path!r}")
        return full

    def append_to_note(self, path: str, text: str) -> dict:
        """Add `text` to the end of the existing note at `path`, on a new line.

        The note's existing text is never changed. Refuses an empty `text`, and a missing,
        hidden or out-of-vault note with NoteNotFound.
        """
        if not text:
            raise WriteRefused("append_to_note needs text to add")
        path = _note_path(path)
        full, rel = self.resolve(path)
        if not full.is_file():
            raise NoteNotFound(path)
        with full.open("a+b") as f:
            f.seek(0, os.SEEK_END)
            lead = b""
            if f.tell():
                f.seek(-1, os.SEEK_END)
                lead = b"" if f.read(1) == b"\n" else b"\n"
            f.write(lead + _with_newline(text).encode())
        return {"path": rel}

    def replace_section(self, path: str, heading: str, text: str) -> dict:
        """Replace the text under one heading of the note at `path` with `text`.

        The section runs from the line after the heading to the next heading of the same or a
        higher level, or the end of the note. The heading line and the blank lines that end
        the section are kept. `heading` is its title, optionally with its `#` marks to pin
        the level. A heading inside frontmatter or a code fence does not count.

        Returns:
            The note's path, the heading line, and `previous`: the text that was replaced.

        Raises:
            NoteNotFound: the note is missing, hidden or outside the vault.
            WriteRefused: no heading matches, or more than one does, or the note is not UTF-8.
        """
        path = _note_path(path)
        full, rel = self.resolve(path)
        if not full.is_file():
            raise NoteNotFound(path)
        original = _read_utf8(full, path)
        start, stop = _section(original, heading, path)
        if not original[:start].endswith("\n"):
            original += "\r\n" if "\r\n" in original else "\n"
            start = stop = len(original)
        newline = "\r\n" if "\r\n" in original else "\n"
        previous = original[start:stop]
        lines = previous.splitlines()
        blank = len(lines) - len(_without_trailing_blanks(lines))
        body = text.replace("\r\n", "\n").strip("\n")
        replacement = (body.replace("\n", newline) + newline if body else "") + (
            newline * blank
        )
        _overwrite(full, original[:start] + replacement + original[stop:])
        return {
            "path": rel,
            "heading": original[:start].splitlines()[-1],
            "previous": previous,
        }

    def move_note(self, path: str, new_path: str) -> dict:
        """Move or rename the note at `path` to `new_path`, and fix the links that break.

        Every visible note's body link that resolved to a note before the move and resolves
        elsewhere after it is rewritten to resolve to the same note again, keeping its
        heading or block anchor, its alias and its `.md` suffix. That covers links to the
        moved note and the moved note's own relative links. Links in frontmatter, in code
        fences and in hidden notes are left as written.

        Returns:
            The new path, the previous path, and `relinked`: each note whose links changed.

        Raises:
            NoteNotFound: `path` names no visible note, or `new_path` is hidden or escapes.
            WriteRefused: `new_path` is taken or refused as `create_note` refuses it, or
                `path` passes through a symlink.
        """
        path = _note_path(path)
        source = self.note(path)
        if source.path != PurePosixPath(*_parts(path)).as_posix():
            raise WriteRefused(f"{path!r} passes through a symlink")
        notes = list(self.notes())
        dest = self._new_note(_note_path(new_path))
        moved_to = dest.relative_to(self.root).as_posix()
        move = NoteMove(
            {n.path: moved_to if n.path == source.path else n.path for n in notes}
        )
        rewrites = {}
        for note in notes:
            if not any(move.broken(t, note.path) for t in note.targets):
                continue
            text = _read_utf8(self.root / note.path, note.path)
            relinked = move.relink(text, note.path)
            if relinked != text:
                rewrites[move.after[note.path]] = relinked
        os.rename(self.root / source.path, dest)
        for rel, text in rewrites.items():
            _overwrite(self.root / rel, text)
        return {
            "path": moved_to,
            "previous_path": source.path,
            "relinked": sorted(rewrites),
        }

    def search(
        self, query: str = "", tag: str = "", path: str = "", limit: int = 20
    ) -> list[dict]:
        """Notes holding every whitespace-separated term of `query`, in their path or body.

        `tag` keeps notes carrying that tag or a nested child of it (`project` matches
        `project/x`); `path` keeps notes under that folder. Results rank by term count.
        """
        terms = query.casefold().split()
        scored = []
        for note in self.notes(path):
            if tag and not _has_tag(note, tag):
                continue
            haystack = f"{note.path}\n{note.body}".casefold()
            if not all(t in haystack for t in terms):
                continue
            scored.append((sum(haystack.count(t) for t in terms), note))
        scored.sort(key=lambda pair: (-pair[0], pair[1].path))
        return [
            {"path": n.path, "title": n.title, "snippet": _snippet(n.body, terms)}
            for _, n in scored[: _limit(limit)]
        ]

    def read_note(self, path: str) -> dict:
        """A note's body, frontmatter, tags and outgoing links, each resolved where it can be.

        A link to a hidden or missing note keeps its target text and resolves to no path.
        """
        note = self.note(path)
        index = LinkIndex(n.path for n in self.notes())
        return {
            "path": note.path,
            "frontmatter": note.frontmatter,
            "body": note.body,
            "tags": sorted(note.tags),
            "links": [
                {"target": t, "path": index.resolve(t, note.path)} for t in note.targets
            ],
        }

    def list_folder(self, path: str = "") -> list[dict]:
        """The visible folders and files directly inside a folder, folders first."""
        full, rel = self.resolve(path)
        if not full.is_dir():
            raise NoteNotFound(path)
        entries = []
        for child in full.iterdir():
            parts = (*_parts(rel), child.name)
            if self.hidden(parts) or child.is_symlink():
                continue
            kind = (
                "folder"
                if child.is_dir()
                else "note"
                if child.name.endswith(NOTE_SUFFIX)
                else "file"
            )
            entries.append({"name": child.name, "path": "/".join(parts), "type": kind})
        return sorted(
            entries, key=lambda e: (e["type"] != "folder", e["name"].casefold())
        )

    def recent_notes(self, limit: int = 20) -> list[dict]:
        """The most recently modified visible notes, newest first."""
        newest = sorted(self.notes(), key=lambda n: (-n.modified, n.path))
        return [
            {
                "path": n.path,
                "title": n.title,
                "modified": datetime.fromtimestamp(
                    n.modified, timezone.utc
                ).isoformat(),
            }
            for n in newest[: _limit(limit)]
        ]

    def backlinks(self, path: str) -> list[dict]:
        """The visible notes with a link that resolves to the note `path` names."""
        target = self.note(path).path
        notes = list(self.notes())
        index = LinkIndex(n.path for n in notes)
        return [
            {"path": n.path, "title": n.title}
            for n in notes
            if n.path != target
            and any(index.resolve(t, n.path) == target for t in n.targets)
        ]


_HEADING = re.compile(r"^(#{1,6})[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$")
_FENCE_LINE = re.compile(r"^ {0,3}(`{3,}|~{3,})")


def _read_utf8(full: Path, path: str) -> str:
    """A note's exact text, line ends included; WriteRefused if it is not UTF-8."""
    try:
        return full.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        raise WriteRefused(f"{path!r} is not UTF-8, so it cannot be edited") from None


def _overwrite(full: Path, text: str) -> None:
    """Rewrite a file in place: never a temporary file under the vault, which would sync."""
    with full.open("r+b") as f:
        f.write(text.encode())
        f.truncate()


def _without_trailing_blanks(lines: list[str]) -> list[str]:
    end = len(lines)
    while end and not lines[end - 1].strip():
        end -= 1
    return lines[:end]


def _section(text: str, heading: str, path: str) -> tuple[int, int]:
    """The offsets of the text under the one heading `heading` names, after its own line.

    Raises WriteRefused when no heading or more than one matches.
    """
    wanted = _HEADING.match(heading.strip())
    level = len(wanted.group(1)) if wanted else None
    title = (wanted.group(2) if wanted else heading).strip()
    if not title:
        raise WriteRefused("replace_section needs a heading")
    headings = []  # (line start, line end, level, title)
    fence = ""
    pos = body_start(text)
    for line in text[pos:].splitlines(keepends=True):
        bare = line.rstrip("\r\n")
        marker = _FENCE_LINE.match(bare)
        if fence:
            if marker and marker.group(1).startswith(fence) and not bare.strip(" `~"):
                fence = ""
        elif marker:
            fence = marker.group(1)
        elif match := _HEADING.match(bare):
            headings.append((pos, pos + len(line), len(match.group(1)), match.group(2)))
        pos += len(line)
    hits = [
        i
        for i, (_, _, lvl, name) in enumerate(headings)
        if name.strip() == title and level in (None, lvl)
    ]
    if not hits:
        raise WriteRefused(f"{path!r} has no heading {heading!r}")
    if len(hits) > 1:
        raise WriteRefused(
            f"{path!r} has {len(hits)} headings {heading!r}; "
            "give its # marks if their levels differ"
        )
    (i,) = hits
    _, start, lvl, _ = headings[i]
    stop = next((h[0] for h in headings[i + 1 :] if h[2] <= lvl), len(text))
    return start, stop
