"""Read directives from a rendered systemd unit.

Typical usage example:

    (user,) = directive(render_component_text("claude-code", "claude-rc.service.j2"), "User")
"""

import re


def directive(unit_text: str, key: str) -> list[str]:
    """Every value assigned to `key`, in order, with backslash continuations folded in."""
    folded = re.sub(r"\\\n\s*", " ", unit_text)
    return [
        line.split("=", 1)[1].strip()
        for line in folded.splitlines()
        if line.strip().startswith(f"{key}=")
    ]
