"""The codes a docs reader cannot look up, and how generated text loses them.

A decision number, a migration step such as `H7.53` and a plan's `slice 3` mean something only to
the sessions that used them. `codes_in` finds them in what a page shows, and `plain` takes them
out of text a generator copies from a code comment or a docstring, where they stay legal.
"""

import re
from functools import cache
from pathlib import Path

from lib.repo_paths import REPO

_STEP = r"[DHMGRC]\d{1,2}(?:\.\d+[a-z]?\d*)"
# D2 draws the diagrams, R2 and B2 hold the backups, and H1 to H4 are heading levels.
_LETTERED = r"(?:D(?!2\b)\d{1,2}|H[5-9]|M\d|G\d{1,2}|C\d|B(?!2\b)\d{1,2})"
_PLAN = (
    r"(?:[Ss]lices? [A-Z]?\d[\d.]*|Phase [A-Z]|[Bb]atch [A-Z]\d+|Wave [A-Z]|Cutover-\d)"
)
_ADR = r"ADR[- ]?(\d{4})"
CODE = re.compile(rf"\b(?:{_ADR}|{_STEP}|{_LETTERED}|{_PLAN})\b")

# One item of a parenthesis that points at a code and says nothing else, such as `D4.4`,
# `target slice R2`, `D5 step 31` or `C1 *Cluster output*`.
_POINTER = re.compile(
    rf"(?:amending |target |contract )?(?:[Ss]lice )?(?:{_STEP}|{_LETTERED}|{_PLAN}|R\d)"
    r"(?: step \d+| \*[^*]+\*)?(?: in \S+)?"
)
_PARENTHESIS = re.compile(r" ?\(([^()]*)\)")


def visible(markdown: str) -> str:
    """`markdown` less its frontmatter, code and link targets, with every line kept in place."""

    def blank(match: re.Match[str]) -> str:
        return "\n" * match.group(0).count("\n")

    text = re.sub(r"\A---\n.*?\n---\n", blank, markdown, flags=re.DOTALL)
    text = re.sub(r"^ *(```|~~~).*?^ *\1", blank, text, flags=re.DOTALL | re.MULTILINE)
    text = re.sub(r"<!--.*?-->", blank, text, flags=re.DOTALL)
    text = re.sub(r"`[^`\n]*`", "``", text)
    text = re.sub(r"\]\([^)]*\)", "]", text)
    return re.sub(r"<?https?://\S+", "", text)


def codes_in(markdown: str) -> list[tuple[int, str]]:
    """Each code a reader of `markdown` meets, with its line number."""
    return [
        (number, match.group(0))
        for number, line in enumerate(visible(markdown).split("\n"), 1)
        for match in CODE.finditer(line)
    ]


def page_title(page: Path) -> str:
    """The page's own heading, which is its sidebar title, or "" when it has none."""
    if not page.is_file():
        return ""
    heading = re.search(r"^# (.+)$", page.read_text(), re.MULTILINE)
    return heading.group(1) if heading else ""


@cache
def decision_titles(root: Path = REPO) -> dict[str, tuple[str, str]]:
    """Each decision record's number, with its title and its file name under `docs/adr/`."""
    return {
        path.name[:4]: (title, path.name)
        for path in (root / "docs" / "adr").glob("[0-9]*.md")
        if (title := page_title(path))
    }


def plain(text: str, root: Path = REPO) -> str:
    """`text` for a page under `docs/reference/`: a record becomes a link to it by title.

    A number no record carries is left as it is, so the page shows the broken reference.
    """
    titles = decision_titles(root)

    def link(match: re.Match[str]) -> str:
        if match.group(1) not in titles:
            return match.group(0)
        title, name = titles[match.group(1)]
        return f"[{title}](../adr/{name})"

    def without_pointers(match: re.Match[str]) -> str:
        items = match.group(1).split(", ")
        kept = [item for item in items if not _POINTER.fullmatch(item)]
        if len(kept) == len(items):
            return match.group(0)
        return f" ({', '.join(kept)})" if kept else ""

    return re.sub(rf"\b{_ADR}\b", link, _PARENTHESIS.sub(without_pointers, text))
