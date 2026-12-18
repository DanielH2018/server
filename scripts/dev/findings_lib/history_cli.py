"""The two history subcommands: `history` searches past findings, `show` prints one.

These two belong together because they are the only handlers that read CLOSED issues on
purpose, and they read them through gh's search index rather than the register list.

WHY SEARCH AND NOT `list --state closed`. A label-filtered `gh issue list` goes through
GitHub's search API, which stops at 1000 issues whatever `--limit` says, and asking for `body`
and `comments` on every one takes about a minute per thousand issues. Once the register passes
1000 closed issues, the oldest findings are unreachable and the read outruns a 120s tool
timeout. A search for a topic returns tens of issues in under a second and does not grow with
the register. `list` reads the open register only.

WHAT A SESSION NEEDS FROM HISTORY. Whether a finding was settled before, and how: the close
outcome (fixed, refuted, accepted, or a hand close), the date, the `--reason` a not-planned
close recorded, and the PR that fixed it. `issue_rows` carries none of the first, the second
or the last, so these rows are built here from two extra gh fields.
"""

import argparse
import json
import re
import sys


# DECIDED: imported as `dev.findings_lib.<leaf>`, never as bare siblings — see the marker in findings.py.
from dev.findings_lib.boundaries import FindingsTools
from dev.findings_lib.cli import Subcommand, example_command
from dev.findings_lib.gh_calls import HISTORY_FIELDS, search_register
from dev.findings_lib.cited_refs import _TRAILER_RE, cited_paths
from dev.findings_lib.issue_model import (
    _LINE_SUFFIX,
    PR_REPO,
    Comment,
    Issue,
    close_outcome,
    parse_issue,
    settled_reason,
)
from lib.json_types import as_object
from lib.exit_codes import FINDINGS_BAD_ARGS

# How many search hits `history` reads back unless `--limit` says otherwise. A topic search
# that needs more than this is too broad to read, and `cmd_history` warns when it fills.
HISTORY_LIMIT = 30

# `close --fixed --pr N` leaves closedByPullRequestsReferences empty, so this comment records the
# PR.
_FIXED_BY_RE = re.compile(r"^Fixed by PR (?:([\w.-]+/[\w.-]+))?#(\d+)\.", re.M)


def closing_prs(issue: Issue, repo: str) -> list[int]:
    """The PR numbers that closed ``issue``, sorted, from either record of it.

    Args:
        issue: an issue read with `closedByPullRequestsReferences` and `comments`.
        repo: the register's `OWNER/NAME`. A reference to a PR in another repo is dropped,
            because a bare `#N` printed beside it would name this repo's PR N.
    """
    prs = {n for slug, n in issue.closing_prs if slug.lower() == repo.lower()}
    for comment in issue.comments:
        # This repo is public; a `Fixed by PR` line from any other account records nothing.
        if comment.by_operator:
            # A qualified line names a PR in that repo; a bare one names this register's own.
            prs.update(
                int(n)
                for where, n in _FIXED_BY_RE.findall(comment.body)
                if not where or where.lower() == repo.lower()
            )
    return sorted(prs)


def history_row(issue: Issue, repo: str) -> dict:
    """One `history` row: what a session needs to judge whether a finding was settled."""
    return {
        "number": issue.number,
        "title": issue.title,
        "outcome": close_outcome(issue),
        "closed": issue.closed_at[:10] or None,
        "reason": settled_reason(issue),
        "prs": closing_prs(issue, repo),
        "url": issue.url,
    }


def cites(issue: Issue, path: str) -> bool:
    """Whether ``issue``'s body cites ``path``, or a file under it when it is a directory.

    Not `cited_paths`: it needs a `/` and a file extension, so it never captures `CLAUDE.md`,
    `prek.toml` or `bin/land`, and `--file CLAUDE.md` dropped all 30 of gh's hits. The path
    matches as a whole token instead. Nothing path-like may precede it, so `CLAUDE.md` does
    not match `k8s/roles/docs/CLAUDE.md`; it may be followed by `/` (a directory),
    `:<line>` or sentence punctuation, but not by more of a name. The trailer is cut first,
    because it names `scripts/dev/findings.py` on every issue.
    """
    body = _TRAILER_RE.sub("", issue.body.replace("\r\n", "\n"))
    token = re.compile(rf"(?<![\w/.-]){re.escape(path.rstrip('/'))}(?![\w-]|\.\w)")
    return token.search(body) is not None


def _print_row(row: dict) -> None:
    print(
        f"#{row['number']:<5} {row['outcome']:<11} {row['closed'] or '-':<10}  "
        f"{row['title']}"
    )
    if row["reason"]:
        print(f"       reason: {row['reason']}")
    if row["prs"]:
        print("       closed by " + ", ".join(f"#{n}" for n in row["prs"]))


def cmd_history(args: argparse.Namespace, tools: FindingsTools) -> int:
    """Handles the ``history`` subcommand: findings in any state that match a topic or a file.

    Search narrows and the body decides for ``--file``. GitHub's tokenizer splits a path
    on `/` and `.`, so a phrase search for one path also returns issues citing its
    neighbours; only an issue whose body cites the path (`cites`) is printed.

    Args:
        args: parsed CLI namespace carrying ``terms``, ``file``, ``limit`` and ``json``.
        tools: the process boundaries the search goes through.

    Returns:
        64 if neither search terms nor ``--file`` were given, 0 otherwise.
    """
    if not args.terms and not args.file:
        sys.stderr.write("history: need search terms, --file, or both\n")
        return FINDINGS_BAD_ARGS
    path = _LINE_SUFFIX.sub("", args.file.strip()) if args.file else None
    query = " ".join([*args.terms, *([f'"{path}"'] if path else [])])
    hits = search_register(query, tools, limit=args.limit)
    if len(hits) >= args.limit:
        # Counted before the `--file` filter: that is the page gh truncated.
        sys.stderr.write(
            f"warning: {args.limit} search hits for {query!r}, the --limit -- older "
            "matches may be past it; narrow the terms or raise --limit\n"
        )
    if path:
        hits = [h for h in hits if cites(h, path)]
    rows = [history_row(h, tools.repo or PR_REPO) for h in hits]
    if args.json:
        print(json.dumps(rows))
        return 0
    for row in rows:
        _print_row(row)
    if not rows:
        print("no findings match")
    return 0


COMMENT_PREVIEW_CHARS = 200


def _comment_text(comment: Comment, full: bool) -> str:
    """A comment whole under `--full`, else its first line cut to `COMMENT_PREVIEW_CHARS`."""
    body = comment.body.strip()
    if full:
        return body
    first = body.splitlines()[0][:COMMENT_PREVIEW_CHARS] if body else ""
    cut = len(body) - len(first)
    return f"{first} [{cut} more chars; --full]" if cut else first


def cmd_show(args: argparse.Namespace, tools: FindingsTools) -> int:
    """Handles the ``show`` subcommand: one finding's body, outcome, closing PR and thread.

    The body prints whole and each comment as its first line, because claim and
    re-observation comments crowd out the thread. ``--full`` prints every comment whole, so
    a refute or accept reason longer than the one line `history` shows is all there. Each
    comment names its author, because this repo is public and a comment from outside it
    is not the operator's word.

    Args:
        args: parsed CLI namespace carrying ``number``, ``json``, ``brief`` and ``full``.
        tools: the process boundaries the issue read goes through.

    Returns:
        3 if the issue is not in the `claude` register, 0 otherwise.
    """
    issue = parse_issue(
        as_object(
            tools.gh_json("issue", "view", str(args.number), "--json", HISTORY_FIELDS),
            "gh issue view",
        )
    )
    if "claude" not in issue.labels:
        sys.stderr.write(f"show: #{args.number} is not a `claude` finding\n")
        return 3
    if args.brief:
        # The fan-out brief's block, for a session working the issue by hand.
        # DECIDED: a call-time import. `precomputed` reaches land.sh's classifier, which
        # reads the `k8s/` tree through `lib.render_guard`. Another repo's batch runs
        # findings.py from a snapshot holding only `launch.SNAPSHOT_PATHS`, with no `k8s/`,
        # and a module-level import crashed every subcommand there on import.
        from dev.findings_lib.precomputed import precomputed

        block = precomputed(cited_paths(issue.body, tools.tracked()))
        print(block.rstrip() if block else f"#{args.number} cites no repo path")
        return 0
    row = history_row(issue, tools.repo or PR_REPO)
    comments = [
        {
            "author": c.author or None,
            "operator": c.by_operator,
            "createdAt": c.created_at or None,
            "body": c.body,
        }
        for c in issue.comments
    ]
    if args.json:
        print(json.dumps({**row, "body": issue.body, "comments": comments}))
        return 0
    _print_row(row)
    print(f"       {row['url']}\n")
    print(issue.body.strip())
    for c in issue.comments:
        who = c.author or None
        if not c.by_operator:
            who = f"{who} (not the operator)"
        day = c.created_at[:10]
        print(f"\n--- {day} {who}\n{_comment_text(c, args.full)}")
    return 0


def _history_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "terms", nargs="*", help="gh search terms, matched against the issue"
    )
    parser.add_argument(
        "--file",
        help="only findings whose body cites this path (a directory matches the files under "
        "it); a `:line` suffix is dropped",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=HISTORY_LIMIT,
        help=f"search hits to read (default {HISTORY_LIMIT}); a full page warns on stderr",
    )
    parser.add_argument("--json", action="store_true")


HISTORY = Subcommand(
    name="history",
    help="search findings in any state by topic or cited file; prints how each closed",
    run=cmd_history,
    arguments=_history_arguments,
)


def _show_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("number", type=int)
    parser.add_argument("--json", action="store_true")
    parser.add_argument(
        "--full",
        action="store_true",
        help="print every comment whole; the default cuts each to its first line",
    )
    parser.add_argument(
        "--brief",
        action="store_true",
        help="print only the deploy plane and the tests the issue's cited paths imply",
    )


SHOW = Subcommand(
    name="show",
    help="one finding's body, outcome, closing PR and comment thread",
    example=example_command("show 1234 --full"),
    run=cmd_show,
    arguments=_show_arguments,
)
