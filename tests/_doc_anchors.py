"""The anchors a docs page answers to, for the tests that follow a link to one."""

import re
from pathlib import Path

_HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*$", re.MULTILINE)
_ID = re.compile(r"""\bid=["']([^"']+)["']""")


def slug(heading: str) -> str:
    """The anchor Python-Markdown's toc extension writes for one heading's text."""
    shown = re.sub(r"\]\([^)]*\)", "]", heading).encode("ascii", "ignore").decode()
    plain = re.sub(r"[^\w\s-]", "", shown).strip().lower()
    return re.sub(r"[-\s]+", "-", plain)


def anchors(page: Path) -> set[str]:
    """Each heading's anchor as Python-Markdown's toc extension writes it, and each explicit HTML id.

    A heading that repeats takes `_1`, `_2` and so on, as the extension numbers it.
    """
    text = re.sub(
        r"^ *```.*?^ *```", "", page.read_text(), flags=re.MULTILINE | re.DOTALL
    )
    found = set(_ID.findall(text))
    for heading in _HEADING.findall(text):
        anchor = base = slug(heading)
        number = 0
        while anchor in found:
            number += 1
            anchor = f"{base}_{number}"
        found.add(anchor)
    return found
