#!/usr/bin/env python3
"""Secret rotation registry: audit + staggered due dates for the secrets in secrets/values/.

Five subcommands:
  consumers — list every role and host that reads one secret, measured from the tree, and the
           command that rotates it. Answers the question a rotation poses and `audit` does
           not: who reads this value?
  sync   — reconcile the registry (secrets/secret_rotation.yml) with the live secret
           names and the dates git holds for them. A new secret is classified into a tier
           and dated today. A row older than the commit that last changed the secret's
           ciphertext moves to that commit's date, and no row moves back. A removed secret's
           row is deleted. Tier overrides are preserved.
  audit  — compute which secrets are due / overdue per tier and print a report. Dates come
           from the registry alone, as the generated Secrets page's do, and nothing is
           written. A row whose tier
           has no cadence (an unknown or retired tier) reads down: nothing would ever audit
           it. With --verdict, exit 1 when the audit reads down, which the daily audit
           wrapper turns into its textfile verdict; --check fails on drift, on unknown tiers
           and on a row that trails git (`git_dates.rows_left_behind`). `sync` and --check
           exit 1 when git cannot date the secrets, as in a shallow clone.
  record — set one row's `last_rotated` to a date only the operator knows, and save: the date
           of an app-side rotation nothing in the tree performed. `sync` writes only dates git
           holds, so without this that row would need a hand edit.
  rename — move one row to the secret's new name, so its date, tier and `source` carry over.
           Git shows a renamed secret as one file removed and another added, which dates
           nothing. Run it before `sync`, which deletes the old name's row.

This file is the CLI. The logic each subcommand runs on lives in modules that import nothing
from here. `secrets_lib/` holds the two libraries only this tool and its generated page use:
`secret_classify` (tier by name) and `secret_registry` (sync, due dates, drift).
Beside this file are `consumers` (who reads a secret), `git_dates` (when a ciphertext last
changed) and `rotation_tools` (every process boundary, injectable).

A secret's name is its file's name, so `sync` and `audit` run without an age key and are safe
in CI. No subcommand writes a secret's value: a rotation is the runbook in
docs/deploy/secret-rotation.md.

Tiers (and default rotation cadence):
  assisted 365d  app-issued / coupled (app password, API key, OIDC secret) — needs an
                 app-side step; the audit reminds, rotation is a documented runbook
  internal —     app-issued, and nothing accepts it from the internet without Authelia
  external 365d  provider-managed (Cloudflare/Discord/Mullvad/SMTP/LLM keys) — mint in
                 the provider console; audit-only
  pinned   730d  MUST NOT be naively swapped (authelia storage encryption key) — needs a
                 dedicated migration command or backups/DB break
  ignore   —     not rotated by itself: a username, an ID or an address, or a digest or key ID
                 that changes only with the credential it belongs to
"""

import argparse
import datetime as dt
from collections.abc import Sequence


from lib.cli_help import ArgumentParser, error
from lib.exit_codes import SECRET_ROTATION_BAD_ARGS
from secrets_mgmt.consumers import tree_consumers
from secrets_mgmt.git_dates import (
    GitDatesUnavailable,
    advance_last_rotated,
    derived_rotation_dates,
    rows_left_behind,
)
from secrets_mgmt.secrets_lib.secret_registry import (
    audit,
    registry_drift,
    sync,
    unknown_tiers,
)
from secrets_mgmt.secrets_lib.registry_model import RegistryError
from secrets_mgmt.rotation_tools import REGISTRY_FILE, RotationTools

# A LITERAL, and it must stay one: gen_doc_fragments.py reads it with `ast.literal_eval` and never
# imports this module. `rotation_tools.DEFAULT_TIER_DAYS` holds the same table for
# secret_registry.py, which may not import this file.
TIER_DAYS = {
    "assisted": 365,
    "internal": None,
    "external": 365,
    "external-90d": 90,
    "pinned": 730,
    "ignore": None,
}

# BACKTICKS ARE LOAD-BEARING: `reference/scripts.py` classifies a script as scheduled when a
# scheduled script's text invokes it, and a line with a backtick reads as prose citing a command.
_ROTATE = (
    "`uv run python scripts/secrets_mgmt/secret.py set %s` writes the new value into the "
    "secret's file, which every reader takes: commit it, and the PR lands with "
    "`./scripts/deploy_tools/land.sh`"
)
_SYNC = "`uv run python scripts/secrets_mgmt/secret_rotation.py sync`"


def cmd_consumers(args: argparse.Namespace) -> int:
    """Print every role and host that reads `args.name`, and the command that rotates it.

    The one subcommand that crosses no boundary `RotationTools` owns: the tree read behind it
    is parameterised by `repo=` instead. `main` adapts the two-argument dispatch for it.
    """
    consumers = tree_consumers(args.name)
    if not consumers:
        print(
            "%s: no role references this secret.\n"
            "That is either a genuinely unused secret or a name that is built up in a "
            "template rather than written literally — check by hand before concluding it is "
            "safe to drop." % args.name
        )
        return 0
    print("%s — %d consumer(s):" % (args.name, len(consumers)))
    for role in sorted(consumers):
        print("  %-22s %s" % (role, consumers[role]))
    print("\nTo rotate it:\n  %s" % (_ROTATE % args.name))
    return 0


def cmd_sync(_args: argparse.Namespace, tools: RotationTools) -> int:
    """Reconcile the registry with the store and git, save it, and print what changed."""
    reg = tools.load_registry()
    added, dropped = sync(reg, tools.sops_names(), tools.today(), tools.tier_days)
    advanced = advance_last_rotated(reg, derived_rotation_dates(tools))
    tools.save_registry(reg)
    print(
        "sync: %d added, %d dropped, %d dated from git"
        % (len(added), len(dropped), len(advanced))
    )
    for n in added:
        print("  + %-40s %s" % (n, reg.entries[n].tier))
    for n in dropped:
        print("  - %s" % n)
    for name, old, new in advanced:
        print("  ~ %-40s %s -> %s" % (name, old, new))
    return 0


def audit_summary(
    res: dict, missing: list, stale: list, unknown: list | None = None
) -> str:
    """The one-line status the audit prints last, which the daily wrapper's journal keeps.

    NAMES the overdue secrets (most-overdue first, capped), so the operator can tell which
    credential came due without SSHing in to read the full report. `unknown` is the rows whose
    tier has no cadence, which `audit` cannot date at all.
    """
    n_over = len(res["overdue"])
    parts = ["%d %s" % (c, t) for t, c in sorted(res["by_tier"].items())]
    if n_over:
        names = [r[0] for r in res["overdue"]]
        shown = ", ".join(names[:5]) + (
            (" +%d more" % (len(names) - 5)) if len(names) > 5 else ""
        )
        summary = "%d secret(s) overdue (%s): %s" % (n_over, ", ".join(parts), shown)
    else:
        summary = "all secrets within rotation window"
    if missing:
        summary += "; %d unregistered (run sync)" % len(missing)
    if stale:
        summary += "; %d stale registry entr%s: %s" % (
            len(stale),
            "y" if len(stale) == 1 else "ies",
            ", ".join(stale),
        )
    if unknown:
        summary += "; %d row(s) with no tier cadence: %s" % (
            len(unknown),
            ", ".join(unknown),
        )
    return summary


def cmd_audit(args: argparse.Namespace, tools: RotationTools) -> int:
    """Print each secret's rotation status and its summary line, and gate on drift.

    Exits 1 when `--check` is given and the registry is out of sync with the store, a row
    carries a tier `tier_days` has no entry for (`unknown_tiers`) or a row trails the date git
    shows for its secret (`rows_left_behind`), and 1
    when `--verdict` is given and the audit reads down — the daily audit runs under a systemd
    timer whose `Restart=on-failure` reruns it every 30 min until it exits 0
    (homelab-secret-rotation-audit.service), and its wrapper writes the exit code as
    the textfile verdict CheckFailed reads. Without `--verdict`, overdue secrets
    are reported but never fail this exit code; those are the daily audit's concern, not a CI
    gate's.
    """
    reg = tools.load_registry()
    # Registry drift: warn by default (so a forgotten `sync` is visible); --check fails on it.
    missing, stale = registry_drift(set(reg.entries), set(tools.sops_names()))
    res = audit(reg, tools.today(), tools.tier_days)
    n_over = len(res["overdue"])
    for name, tier, d, days_left in res["all"]:
        flag = "OVERDUE" if days_left < 0 else ("soon" if days_left <= 14 else "ok")
        print("  %-7s %-40s %-9s due %s (%+d d)" % (flag, name, tier, d, days_left))
    unknown = unknown_tiers(reg, tools.tier_days)
    for name in unknown:
        print(
            "  UNKNOWN %-40s %-9s no cadence: nothing audits this tier"
            % (name, reg.entries[name].tier)
        )
    summary = audit_summary(res, missing, stale, unknown)
    # ADDITIVE, deliberately: an external fault says nothing about the secrets, so the audit keeps
    # enumerating overdue ones.
    extra_down = getattr(args, "extra_down", None)
    if extra_down:
        summary = f"{extra_down}; {summary}"
        print("audit: forced DOWN by --extra-down")
    # `stale` counts too, so the daily verdict and the CI `--check` gate agree on registry drift.
    ok = n_over == 0 and not missing and not stale and not unknown and not extra_down
    print("audit: verdict=%s %s" % ("up" if ok else "down", summary))
    if getattr(args, "verdict", False) and not ok:
        return 1
    # --check gates registry sync and tier cadence, NOT overdue: a due secret must not block an
    # unrelated commit. Read-only.
    if getattr(args, "check", False) and stale:
        error(
            "no secret has the name of registry row %s — run %s and commit. After a rename, "
            "run `rename <old> <new>` first, which keeps the row's date and tier."
            % (", ".join(stale), _SYNC)
        )
        return 1
    if getattr(args, "check", False) and missing:
        error(
            "the registry has no row for %s — run %s and commit."
            % (", ".join(missing), _SYNC)
        )
        return 1
    if getattr(args, "check", False) and unknown:
        error(
            "registry rows %s carry a tier with no cadence; the tiers are %s"
            % (", ".join(unknown), ", ".join(tools.tier_days))
        )
        return 1
    if getattr(args, "check", False) and (
        behind := rows_left_behind(reg, derived_rotation_dates(tools))
    ):
        error(
            "git shows a later rotation than the registry records for %s — run %s and commit."
            % (", ".join(behind), _SYNC)
        )
        return 1
    return 0


def cmd_record(args: argparse.Namespace, tools: RotationTools) -> int:
    """Set `args.key`'s `last_rotated` to `args.last_rotated` and save the registry.

    Moves the date in EITHER direction, unlike `advance_last_rotated`: here the operator is the
    evidence. A key the registry lacks and a date after today are refused. Not the
    `source: record` field — that marks a value SOPS only records; this records a DATE, for any
    row.
    """
    reg = tools.load_registry()
    if args.last_rotated > tools.today():
        error("%s is after today (%s)" % (args.last_rotated, tools.today()))
        return SECRET_ROTATION_BAD_ARGS
    if args.key not in reg.entries:
        error("%s is not in the registry — run %s first" % (args.key, _SYNC))
        return SECRET_ROTATION_BAD_ARGS
    old = reg.entries[args.key].last_rotated
    reg.entries[args.key].last_rotated = args.last_rotated
    tools.save_registry(reg)
    print(
        "record: %s last_rotated %s -> %s"
        % (args.key, old.isoformat() if old else None, args.last_rotated.isoformat())
    )
    return 0


def cmd_rename(args: argparse.Namespace, tools: RotationTools) -> int:
    """Move the row of `args.old` to `args.new` and save the registry.

    Refused when `old` has no row, or when `new` has one: `sync` ran first and dated it today.
    """
    reg = tools.load_registry()
    if args.old not in reg.entries:
        error("%s is not in the registry" % args.old)
        return SECRET_ROTATION_BAD_ARGS
    if args.new in reg.entries:
        error(
            "%s already has a row — restore %s from git, then run `rename` before `sync`"
            % (args.new, REGISTRY_FILE)
        )
        return SECRET_ROTATION_BAD_ARGS
    reg.entries[args.new] = reg.entries.pop(args.old)
    tools.save_registry(reg)
    print("rename: %s -> %s" % (args.old, args.new))
    return 0


def build_parser() -> ArgumentParser:
    """The command line: one subparser per subcommand, each naming its function as `func`."""
    p = ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("sync").set_defaults(func=cmd_sync)
    pc = sub.add_parser("consumers")
    pc.add_argument("name", help="the secret's name")
    # `consumers` crosses no boundary, so it takes no `tools`; the adapter keeps dispatch uniform.
    pc.set_defaults(func=lambda args, _tools: cmd_consumers(args))
    pa = sub.add_parser("audit")
    pa.add_argument(
        "--verdict",
        dest="verdict",
        action="store_true",
        help="exit 1 when the audit reads down (the daily wrapper's textfile verdict)",
    )
    pa.add_argument(
        "--extra-down",
        metavar="REASON",
        help="force DOWN and prefix REASON to the summary line, while still reporting "
        "every overdue secret (for a fault the caller detected, not the registry)",
    )
    pa.add_argument(
        "--check",
        action="store_true",
        help="exit non-zero if the registry is out of sync with the secrets' files or trails "
        "their git history (CI gate)",
    )
    pa.set_defaults(func=cmd_audit)
    prec = sub.add_parser(
        "record",
        help="set one row's last_rotated to a date only the operator knows (an app-side "
        "rotation) — unrelated to the `source: record` field",
    )
    prec.add_argument("--key", required=True, help="the secret's name")
    prec.add_argument(
        "--last-rotated",
        required=True,
        type=dt.date.fromisoformat,
        metavar="YYYY-MM-DD",
        help="the date the credential was last rotated; may be earlier than what is recorded",
    )
    prec.set_defaults(func=cmd_record)
    pren = sub.add_parser(
        "rename", help="move one row to the secret's new name; run it before `sync`"
    )
    pren.add_argument("old", help="the name the row has")
    pren.add_argument("new", help="the name of the secret's file")
    pren.set_defaults(func=cmd_rename)
    return p


def main(argv: Sequence[str] | None = None, tools: RotationTools | None = None) -> int:
    """Dispatch to the subcommand and return its exit code."""
    args = build_parser().parse_args(argv)
    try:
        return args.func(args, tools or RotationTools())
    except RegistryError as e:
        error("%s is malformed: %s" % (REGISTRY_FILE, e))
        return 1
    except GitDatesUnavailable as e:
        error("git cannot date the secrets: %s" % e)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
