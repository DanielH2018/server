#!/usr/bin/env python3
"""The `block-footguns` rule that keeps agents off the Flux deploy plane's writes.

- `tag_move_problem` denies any command that moves an OCI tag. A moved tag is what Flux
  applies, and the promote workflow's `tag` job alone moves `prod`.
- `prod_digest_ask` asks the operator before a hand-written `PROD_DIGEST`, which hides a moved
  `prod` from the deploy-pipeline exporter (contracts.md, C2).

DECIDED: a `DEPLOY_HOLD` write gets no verdict, a clear included (operator, 2027-01-01). Who may
clear which hold is a written rule (docs/deploy/flux-deploy-plane.md, *Clearing a hold*), and
`land.sh --clear-deploy-hold` checks it for a session.

`TAG_MOVES` is exported because the hook's binary gate reads it.
"""

from _hook_common import invokes, strip_shell_keywords

# A GitHub repository variable. GitHub matches names without regard to case.
DIGEST_VARIABLE = "PROD_DIGEST"
# Any of these flags turns `gh api`'s default method from GET to POST.
_GH_API_FIELD_FLAGS = ("-f", "-F", "--field", "--raw-field", "--input")
# The commands that move an OCI tag, each as `invokes` matches it.
TAG_MOVES = (("flux", "tag", "artifact"), ("crane", "tag"), ("oras", "tag"))


def _gh_api_method(words: list[str]) -> str:
    """The HTTP method a `gh api` argv sends, upper-cased, as gh resolves it.

    An explicit `-X`/`--method` wins. Without one gh sends POST when the call carries a field,
    and GET otherwise.
    """
    for i, word in enumerate(words):
        if word in ("-X", "--method") and i + 1 < len(words):
            return words[i + 1].upper()
        if word.startswith("--method="):
            return word.partition("=")[2].upper()
        if word.startswith("-X") and len(word) > 2:
            return word[2:].upper()
    has_field = any(
        word in _GH_API_FIELD_FLAGS
        or _attached_field(word) is not None
        or word.startswith("--input=")
        for word in words
    )
    return "POST" if has_field else "GET"


def _attached_field(word: str) -> str | None:
    """The `key=value` a field flag carries in the same word, or None.

    gh's flag parser takes a value attached to the flag as well as one in the next word:
    `-fname=X`, `-Fname=X`, `--field=name=X` and `--raw-field=name=X` all add the field
    `name=X`.
    """
    for prefix in ("--field=", "--raw-field="):
        if word.startswith(prefix):
            return word[len(prefix) :]
    if word[:2] in ("-f", "-F") and len(word) > 2:
        return word[2:]
    return None


def _api_names_digest(words: list[str]) -> bool:
    """Whether a `gh api` argv names `PROD_DIGEST`.

    Two shapes: the variable's own path (`.../actions/variables/PROD_DIGEST`, which PATCH and
    DELETE take), and the collection path with a `name=` field (`.../actions/variables -f
    name=PROD_DIGEST`, which POST takes to create one). The field may be its own word or
    attached to its flag.
    """
    return any(
        f"/VARIABLES/{DIGEST_VARIABLE}" in word.upper()
        or (_attached_field(word) or word).upper() == f"NAME={DIGEST_VARIABLE}"
        for word in words
    )


def tag_move_problem(stage: list[str]) -> str | None:
    """A command that moves an OCI tag (`flux tag artifact`, `crane tag`, `oras tag`), or None.

    A `flux push artifact` straight to `:prod` passes this textual check. The boundary is that
    no agent token carries `write:packages` (`docs/deploy/flux-deploy-plane.md`); this rule is the
    second layer.
    """
    words = strip_shell_keywords(stage)
    for prefix in TAG_MOVES:
        if invokes(words, prefix):
            return (
                f"`{' '.join(prefix)}` moves an OCI tag. The cluster follows the `prod` tag of "
                "homelab-manifests, and only the promote workflow's `tag` job moves it, after "
                "`promote.py decide` picks the commit. To stop promotion, set DEPLOY_HOLD: "
                "`gh variable set DEPLOY_HOLD --body <reason> -R DanielH2018/server`."
            )
    return None


def prod_digest_ask(stage: list[str]) -> str | None:
    """Why the operator must approve this `PROD_DIGEST` write, or None for any other command.

    A textual guard breaks on an indirection: a variable name held in a shell variable, an
    env file that names the variable, and the web UI all pass it.
    """
    words = strip_shell_keywords(stage)
    if invokes(words, ("gh", "variable", "set")) or invokes(
        words, ("gh", "variable", "delete")
    ):
        writes = DIGEST_VARIABLE in {word.upper() for word in words}
    else:
        writes = (
            invokes(words, ("gh", "api"))
            and _gh_api_method(words) not in ("GET", "HEAD")
            and _api_names_digest(words)
        )
    if not writes:
        return None
    return (
        "PROD_DIGEST is written by the promote workflow's `tag` job alone, and a hand "
        "write hides a moved `prod` from the deploy-pipeline exporter. Approve it only to "
        "repair the variable to the digest `prod` names."
    )
