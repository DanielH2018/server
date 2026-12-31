"""The allowlist ratchets: the parser and the comparison, as functions over mappings and strings.

The one exception is `Ratchet.allowlist()`, which reads the list file the dataclass points at. The
census of the tree is `tests/_ratchet_census.py`, and the patch counter is
`tests/_ratchet_patches.py`.

The cap is 0. An allowlist records what the files that already exceed it do today, and an entry may
only fall or disappear. A count that differs from its own entry fails (`Ratchet.violations`). A
branch that grows a file and raises its line in the same diff passes, and the raised number is
there for the reviewer to see.

# DECIDED: an entry has to MATCH its file, not merely bound it.
The gap a bound leaves is regrowth headroom no check reports. `tighten` below writes the edit, and
the `tighten-ratchet-allowlists` prek hook runs it on every commit touching Python.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path


def parse_allowlist(text: str) -> dict[str, int]:
    """`<path> <max>` lines, in file order, rejecting a duplicate or a malformed line.

    A duplicate is the merge artifact this format invites: two PRs adding the same path with
    different maxima, where last-wins would silently RAISE one of them.
    """
    parsed: dict[str, int] = {}
    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        match line.split():
            case [path, number] if number.isdigit():
                if path in parsed:
                    raise ValueError(f"line {lineno}: {path} is listed twice")
                parsed[path] = int(number)
            case _:
                raise ValueError(f"line {lineno}: expected `<path> <max>`, got {raw!r}")
    return parsed


@dataclass(frozen=True)
class Ratchet:
    """One allowlist and the message it fails with."""

    path: Path
    unit: str
    remedy: str

    def allowlist(self) -> dict[str, int]:
        return parse_allowlist(self.path.read_text())

    def violations(
        self, counts: Mapping[str, int], allow: Mapping[str, int]
    ) -> list[str]:
        """Every way `counts` disagrees with `allow`, as sentences naming the fix."""
        name = self.path.name
        found = []
        for rel, count in sorted(counts.items()):
            listed = allow.get(rel)
            if listed is None:
                if count:
                    found.append(
                        f"{rel}: {count} {self.unit}, over the cap of 0. {self.remedy} "
                        f"If it is a file an earlier slice was meant to shrink, its line went "
                        f"missing from {name} — restore it rather than adding a new one."
                    )
            elif count > listed:
                found.append(
                    f"{rel}: {count} {self.unit}, over its allowlisted max of {listed}. "
                    f"{name} only ever falls: lower the file, not the bar."
                )
            elif not count:
                found.append(
                    f"{rel}: 0 {self.unit} — remove it from {name}. The list records "
                    f"remaining work only."
                )
            # DECIDED: an entry has to MATCH its file, not merely bound it, as
            # this module's docstring says.
            elif count < listed:
                found.append(
                    f"{rel}: {count} {self.unit}, under its allowlisted max of {listed} — "
                    f"lower that line in {name} to {count}. An entry records what the file "
                    f"is today; the gap is regrowth headroom nothing would report."
                )
        for rel in sorted(set(allow) - set(counts)):
            found.append(
                f"{rel}: listed in {name} at {allow[rel]} {self.unit}, but no tracked file "
                f"has that path — delete the line, or fix the path if the file moved."
            )
        return found


def tighten(text: str, counts: Mapping[str, int]) -> str:
    """`text` with every entry lowered to what its file is today, leaving the rest verbatim.

    The three edits a shrink needs, and nothing else:

    - an entry over its file's count falls to that count;
    - an entry for a path no tracked file has is deleted;
    - an entry for a file whose count is 0 is deleted, because the list records remaining
      work only.

    An entry at or UNDER its file's count is left exactly as written, so a file that grew
    still fails `Ratchet.violations` — a fixer that raised a bar would be the ratchet's
    opposite. Comments, blank lines and anything this grammar does not recognise pass
    through unchanged, which keeps the header block and the sort order intact.
    """
    kept: list[str] = []
    for raw in text.splitlines():
        match raw.split("#", 1)[0].strip().split():
            case [path, number] if number.isdigit():
                count = counts.get(path)
                if not count:
                    continue
                # Rewriting the number inside the line leaves a trailing comment and its spacing
                # alone.
                kept.append(
                    raw
                    if count >= int(number)
                    else raw.replace(f"{path} {number}", f"{path} {count}", 1)
                )
            case _:
                kept.append(raw)
    return "".join(f"{line}\n" for line in kept)
