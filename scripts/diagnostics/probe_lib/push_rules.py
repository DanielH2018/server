"""`probe.py push-rules <branch>` — which GitHub ruleset a push of HEAD to a branch meets, and why.

GitHub words every ruleset refusal and every bypass notice the same way, and names neither the
ruleset nor the reason: `remote: - Cannot update this protected ref.` Sessions spent two or
three calls each time working out which of this repo's three rulesets had answered and whether
the push had landed at all. The causes seen were an unsigned commit (the CI ruleset's
`required_signatures`), the agent branch fence (`creation`/`update` outside the agent's own
prefix) and a `docs-refresh/*` branch the fence also covers.

This reads, in order:

- `GET repos/<slug>/rules/branches/<branch>`: every active rule whose conditions match the
  branch, each tagged with its `ruleset_id`. GitHub does the ref-pattern matching, so the probe
  never re-implements `include`/`exclude` globbing.
- `GET repos/<slug>/rulesets/<id>` once per distinct ruleset: its `name`, `enforcement` and
  `current_user_can_bypass`. That last field answers for the `gh` login, which is printed,
  because `git push` may authenticate as another account. An anonymous read omits it, and the
  probe then reports the bypass as unknown and counts the rule as refusing.
- Local git state for the push itself: whether the branch is on the remote (`creation` versus
  `update`), whether the remote head is an ancestor of the pushed revision (`non_fast_forward`),
  and which commits not on any remote-tracking ref carry no signature at all
  (`required_signatures`), read as `git log --format='%H %G?'`. `N` is the one status git
  gives without verifying anything, so it holds whatever keys this checkout trusts. GitHub
  verifies a signature against the pusher's registered key, which a local read cannot see, so
  a signed commit under that rule is reported with a caveat rather than as passing.

Exit codes: 0 when no rule refuses the push (bypassed rules are listed, since GitHub still
prints them as `Bypassed rule violations` on a push that lands), 1 when at least one rule
refuses it, 75 when a read failed.
"""

import argparse
import json
import re
import subprocess
import sys
import urllib.parse
from collections.abc import Container, Mapping, Sequence
from dataclasses import dataclass, field

from diagnostics.probe_lib.cli_parser import Subcommand
from lib.exit_codes import PROBE_FAILED, PROBE_OK, PROBE_UNREADABLE
from lib.gh import gh
from lib.git import git
from lib.json_types import JsonObject, JsonValue, as_list, as_object

# A github.com remote as an https or ssh URL, or in scp form, matched against the whole string.
# A userinfo holds no `/`, so a `github.com` in another host's path cannot match.
_SLUG = re.compile(
    r"(?:(?:https?|ssh)://(?:[^/\s?#@]+@)?github\.com(?::\d+)?/"
    r"|(?:[^/\s@:]+@)?github\.com:)"
    r"(?P<slug>[^/\s]+/[^/\s]+?)(?:\.git)?/?"
)

# Only `always` lets a direct push through; `pull_requests_only` bypasses on PR merge, never on
# push.
BYPASS_ON_PUSH = "always"


class Unreadable(Exception):
    """A git or gh read failed, so the probe observed nothing and exits 75."""


@dataclass
class PushFacts:
    """What a push of `rev` to `branch` would do, read from the local checkout."""

    branch: str
    exists: bool
    fast_forward: bool
    unsigned: list[str] = field(default_factory=list)
    signed: list[str] = field(default_factory=list)
    merges: list[str] = field(default_factory=list)


type RuleRow = tuple[str, int, str, str, JsonValue]


def _checked(argv: Sequence[str], proc: subprocess.CompletedProcess[str]) -> str:
    """`proc`'s stdout; a non-zero exit raises `Unreadable` naming the command and its stderr."""
    if proc.returncode != 0:
        raise Unreadable(
            f"{' '.join(argv[:3])} exited {proc.returncode}: {proc.stderr.strip()}"
        )
    return proc.stdout


def run_git(
    *args: str, ok_codes: Container[int] = (0,)
) -> subprocess.CompletedProcess[str]:
    """Run one git read; an exit outside `ok_codes` raises `Unreadable` with its stderr."""
    try:
        proc = git(*args, check=False, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Unreadable(f"git {' '.join(args[:2])}: {exc}") from exc
    if proc.returncode not in ok_codes:
        # A code outside ok_codes is never 0 here, so this raises.
        _checked(["git", *args], proc)
    return proc


def run_gh(*args: str) -> str:
    """Run one `gh` read and return its stdout; a failure raises `Unreadable`."""
    try:
        proc = gh(*args, check=False, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Unreadable(f"gh {' '.join(args[:2])}: {exc}") from exc
    return _checked(["gh", *args], proc)


def repo_slug(remote_url: str) -> str | None:
    """`owner/name` from a GitHub remote URL, or None for a remote that is not GitHub."""
    match = _SLUG.fullmatch(remote_url.strip())
    return match.group("slug") if match else None


def signature_status(log_text: str) -> tuple[list[str], list[str]]:
    """Split `git log --format='%H %G?'` output into (unsigned, signed) SHA lists.

    `N` means the commit carries no signature. Every other status (`G`, `U`, `E`, `B` and the
    rest) means it carries one, which GitHub may or may not verify.
    """
    unsigned: list[str] = []
    signed: list[str] = []
    for line in log_text.splitlines():
        sha, _, status = line.partition(" ")
        if sha:
            (unsigned if status.strip() == "N" else signed).append(sha)
    return unsigned, signed


def read_push_facts(branch: str, rev: str, remote: str) -> PushFacts:
    """Read the push's shape from git: remote head, ancestry, and the commits it would add."""
    listing = run_git("ls-remote", remote, f"refs/heads/{branch}").stdout.split()
    remote_head = listing[0] if listing else None
    pushed = run_git("rev-parse", "--verify", f"{rev}^{{commit}}").stdout.strip()
    fast_forward = True
    if remote_head:
        # 1 is 'not an ancestor'; anything else, such as an object never fetched, is a read that
        # answered nothing.
        try:
            probe = run_git(
                "merge-base", "--is-ancestor", remote_head, pushed, ok_codes=(0, 1)
            )
        except Unreadable as exc:
            raise Unreadable(f"{exc} (fetch {remote} first)") from exc
        fast_forward = probe.returncode == 0
    log = run_git("log", "--format=%H %G?", pushed, "--not", f"--remotes={remote}")
    unsigned, signed = signature_status(log.stdout)
    merges = run_git(
        "rev-list", "--merges", pushed, "--not", f"--remotes={remote}"
    ).stdout.split()
    return PushFacts(
        branch, remote_head is not None, fast_forward, unsigned, signed, merges
    )


def why_it_binds(rule_type: str, facts: PushFacts) -> str | None:
    """Why a rule of `rule_type` refuses this push, or None when this push does not trip it."""
    if rule_type == "creation":
        return None if facts.exists else "creating this branch is restricted"
    if rule_type == "update":
        return "updating this branch is restricted" if facts.exists else None
    if rule_type == "deletion":
        return None  # only a delete trips it, and the probe reads a push
    if rule_type == "non_fast_forward":
        if facts.exists and not facts.fast_forward:
            return "the push is not a fast-forward of the remote head (a force-push)"
        return None
    if rule_type == "required_signatures":
        if facts.unsigned:
            shas = ", ".join(s[:9] for s in facts.unsigned)
            return f"unsigned commits: {shas}"
        return None
    if rule_type == "required_linear_history":
        if facts.merges:
            return f"merge commits: {', '.join(s[:9] for s in facts.merges)}"
        return None
    if rule_type == "pull_request":
        return "changes must arrive through a pull request"
    if rule_type == "required_status_checks":
        return "required status checks must pass first, which a direct push cannot"
    return f"a `{rule_type}` rule, which this probe does not evaluate locally"


def _ruleset_id(rule: JsonObject) -> int:
    rid = rule["ruleset_id"]
    if not isinstance(rid, int):
        raise TypeError(f"ruleset_id: expected an integer, got {type(rid).__name__}")
    return rid


def evaluate(
    rules: Sequence[JsonObject],
    rulesets: Mapping[int, JsonObject],
    facts: PushFacts,
) -> tuple[list[RuleRow], list[RuleRow]]:
    """Split the rules that match the branch into refusing and bypassed rows.

    `rules` is the `rules/branches` listing; `rulesets` maps a ruleset id to its GET body. A
    ruleset whose enforcement is not `active` (an `evaluate` dry run) refuses nothing.

    Returns (refusing, bypassed): lists of (ruleset name, ruleset id, rule type, reason, bypass).
    """
    refusing: list[RuleRow] = []
    bypassed: list[RuleRow] = []
    for rule in rules:
        rid = _ruleset_id(rule)
        body = rulesets[rid]
        if body.get("enforcement") != "active":
            continue
        rule_type = str(rule["type"])
        reason = why_it_binds(rule_type, facts)
        if reason is None:
            continue
        bypass = body.get("current_user_can_bypass")
        row = (str(body.get("name", "?")), rid, rule_type, reason, bypass)
        (bypassed if bypass == BYPASS_ON_PUSH else refusing).append(row)
    return refusing, bypassed


def signature_rule_applies(
    rules: Sequence[JsonObject], rulesets: Mapping[int, JsonObject]
) -> bool:
    """True when an active ruleset puts `required_signatures` on the branch."""
    return any(
        r["type"] == "required_signatures"
        and rulesets[_ruleset_id(r)].get("enforcement") == "active"
        for r in rules
    )


def format_report(
    facts: PushFacts,
    refusing: Sequence[RuleRow],
    bypassed: Sequence[RuleRow],
    login: str,
    remote_url: str,
    signatures_required: bool = False,
) -> str:
    """The text view: one line per binding rule, then who the bypass answers were for.

    With `signatures_required`, a push carrying signed commits gets a caveat line: the probe
    sees that each is signed, never whether GitHub holds the key that signed it.
    """
    state = "on the remote" if facts.exists else "not on the remote (a push creates it)"
    lines = [f"branch {facts.branch}: {state}"]
    if not refusing and not bypassed:
        lines.append("no active ruleset rule binds this push")
    for name, rid, rtype, reason, bypass in refusing:
        why_not = (
            "bypass unknown (anonymous read)"
            if bypass is None
            else f"bypass for this login: {bypass}"
        )
        lines.append(
            f"  REFUSES   ruleset {name!r} ({rid}) rule {rtype}: {reason}; {why_not}"
        )
    for name, rid, rtype, reason, _bypass in bypassed:
        lines.append(f"  bypassed  ruleset {name!r} ({rid}) rule {rtype}: {reason}")
    if signatures_required and facts.signed:
        lines.append(
            f"  caveat    required_signatures: {len(facts.signed)} signed commit(s) pass "
            "only if GitHub holds the signing key on the pushing account; this probe cannot "
            "check that, so a refusal here means an unregistered key."
        )
    if bypassed:
        lines.append(
            "GitHub still prints a bypassed rule as `remote: Bypassed rule violations for "
            f"refs/heads/{facts.branch}:` on a push that lands."
        )
    lines.append(
        f"Bypass answers are for gh login {login or '(anonymous)'}; git push authenticates "
        f"through {remote_url}, which may be another account."
    )
    return "\n".join(lines)


def run_push_rules(ns: argparse.Namespace) -> int:
    """Read the rules for `ns.branch`, evaluate them against a push of `ns.rev`, print them."""
    try:
        remote_url = run_git("remote", "get-url", ns.remote).stdout.strip()
        slug = repo_slug(remote_url)
        if slug is None:
            raise Unreadable(
                f"remote {ns.remote} ({remote_url}) is not a GitHub remote"
            )
        branch_path = urllib.parse.quote(ns.branch, safe="")
        listing = json.loads(
            run_gh("api", f"repos/{slug}/rules/branches/{branch_path}")
        )
        rules = [as_object(r, "rule") for r in as_list(listing, "rules")]
        rulesets = {
            rid: as_object(
                json.loads(run_gh("api", f"repos/{slug}/rulesets/{rid}")), "ruleset"
            )
            for rid in dict.fromkeys(_ruleset_id(r) for r in rules)
        }
        facts = read_push_facts(ns.branch, ns.rev, ns.remote)
        refusing, bypassed = evaluate(rules, rulesets, facts)
        signatures_required = signature_rule_applies(rules, rulesets)
    # An unexpected response shape is a read that answered nothing, never a verdict: exit 1 would
    # read as 'a rule refuses'.
    except (Unreadable, ValueError, TypeError, KeyError, AttributeError) as exc:
        print(f"probe push-rules: could not read: {exc}", file=sys.stderr)
        return PROBE_UNREADABLE
    try:
        login = run_gh("api", "user", "--jq", ".login").strip()
    except Unreadable:
        login = ""
    print(
        format_report(facts, refusing, bypassed, login, remote_url, signatures_required)
    )
    return PROBE_FAILED if refusing else PROBE_OK


def _arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "branch", help="the branch the push targets, without refs/heads/"
    )
    parser.add_argument(
        "--rev", default="HEAD", help="the revision pushed (default HEAD)"
    )
    parser.add_argument(
        "--remote",
        default="origin",
        help="the GitHub remote pushed to (default origin)",
    )


PUSH_RULES = Subcommand(
    name="push-rules",
    summary="which GitHub ruleset rule a push of HEAD to a branch meets, and whether this "
    "login bypasses it (exit 1 when a rule refuses the push)",
    help="which GitHub ruleset rule a push of a revision to a branch meets, and whether "
    "the gh login bypasses it",
    arguments=_arguments,
    run=run_push_rules,
    exits=(
        "no rule refuses the push (bypassed rules are still listed)",
        "at least one rule refuses it",
    ),
    dry_run=False,
)
