"""The filter that reduces a YAML template's source to the lines that declare something.

Five verify and precheck Jobs digest their pod's Secret templates as unrendered source text,
so no secret value enters the digest. Passing that text through `strip_yaml_comments` first
keeps a comment-only edit to a Secret template from renaming the Job, while a renamed key or
a new `{{ ... }}` reference still does. The source cannot be parsed as YAML instead: an
unrendered `{{ ... }}` value can fail to parse.

Typical usage example:

    {{ lookup('file', role_file('templates/secret.yaml.j2')) | strip_yaml_comments }}
"""

import re

# A line that opens a `|` or `>` block scalar, such as `key: |` or `- >-`.
_BLOCK_OPENER = re.compile(r"(?:^|\s)[|>][-+1-9]*$")


def strip_yaml_comments(text: str) -> str:
    """`text` without its blank lines and its whole-line `#` comments, joined by newlines.

    A `#` line indented deeper than the line opening a block scalar is the scalar's data, so
    it stays. A blank line goes wherever it is, inside a block scalar too. A trailing comment
    after a value stays, since a `#` inside a value cannot be told from one without parsing.
    """
    kept = []
    block_indent: int | None = None
    for line in str(text).splitlines():
        body = line.strip()
        if not body:
            continue
        indent = len(line) - len(line.lstrip())
        if block_indent is not None and indent > block_indent:
            kept.append(line)
            continue
        block_indent = None
        if body.startswith("#"):
            continue
        kept.append(line)
        if _BLOCK_OPENER.search(line.rstrip()):
            block_indent = indent
    return "\n".join(kept)
