"""The text of an agent file and of a doc: its `## ` sections, its frontmatter, a doc appended.

ablate.py builds every arm from these, so an arm differs from the baseline only in the text
it removes or replaces.
"""

import re

_FRONTMATTER = re.compile(r"\A(---\n.*?\n---\n?)(.*)\Z", re.S)
_FENCE = re.compile(r"^(```|~~~)")


def split_sections(md: str) -> tuple[str, list[tuple[str, str]]]:
    """Split a doc into its preamble and its `## ` sections, in doc order.

    Each section's text runs from its heading line up to the next `## ` heading, so it
    carries its `###` subsections with it. A `## ` line inside a code fence is not a heading.
    """
    preamble: list[str] = []
    sections: list[tuple[str, list[str]]] = []
    in_fence = False
    for line in md.splitlines(keepends=True):
        if _FENCE.match(line):
            in_fence = not in_fence
        if not in_fence and line.startswith("## "):
            sections.append((line[3:].strip(), [line]))
        elif sections:
            sections[-1][1].append(line)
        else:
            preamble.append(line)
    return "".join(preamble), [(h, "".join(body)) for h, body in sections]


def doc_without(md: str, heading: str) -> str:
    preamble, sections = split_sections(md)
    if heading not in [h for h, _ in sections]:
        raise KeyError(f"no '## {heading}' section")
    return preamble + "".join(text for h, text in sections if h != heading)


def without_body(agent_md: str) -> str:
    """The agent file's frontmatter alone, which the engine still loads as the agent."""
    m = _FRONTMATTER.match(agent_md)
    if not m:
        raise ValueError("agent file has no YAML frontmatter")
    return m.group(1)


def with_doc(agent_md: str, doc_label: str, doc_text: str | None) -> str:
    """The agent file with the doc appended to its body; unchanged when doc_text is None.

    The framing copies how a live session introduces a project CLAUDE.md, so the agent
    reads the doc the way a dispatched subagent would.
    """
    if doc_text is None:
        return agent_md
    head = without_body(agent_md)
    body = agent_md[len(head) :]
    return (
        f"{head}{body.rstrip()}\n\n"
        f"Contents of {doc_label} (project instructions, checked into the codebase):\n\n"
        f"{doc_text.rstrip()}\n"
    )
