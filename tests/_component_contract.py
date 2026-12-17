"""The `## Autonomous-role contract` sections of a host component's `CLAUDE.md`.

The census row in `tests/repo/_component_contract_row.py` reads a contract through this module.
"""

import re

HEADING = "Autonomous-role contract"


def sections(doc: str) -> list[str]:
    """Each `## Autonomous-role contract` section of `doc`, up to the next `## ` heading."""
    return re.findall(rf"^## {HEADING}.*?(?=^## |\Z)", doc, re.MULTILINE | re.DOTALL)
