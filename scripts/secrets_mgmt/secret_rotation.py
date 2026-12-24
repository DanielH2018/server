#!/usr/bin/env python3
"""Secret rotation registry: audit + staggered due dates for secrets/secrets.yml.

Four subcommands:
  consumers — list every role that references one secret, measured from the tree, with the
           exact commands that make a rotation take effect. Answers the question a rotation
           poses and `audit` does not: who is still holding the old value? Setup-plane roles
           and host packages are called out separately, each with its own apply command.
  sync   — reconcile the registry (secrets/secret_rotation.yml) with the live secret
           names and the dates git holds for them. A new secret is classified into a tier
           and dated today. A row older than the commit that last changed the secret's
           ciphertext moves to that commit's date, and no row moves back. A removed secret's
           row is deleted when git_dates.RETIRED lists it, and reported stale otherwise,
           since a renamed key's row waits for `record`. Tier overrides are preserved.
  audit  — compute which secrets are due / overdue per tier and print a report. Dates come
           from the registry alone, as the generated Secrets page's do, and nothing is
           written. A row whose tier
           has no cadence (an unknown or retired tier) reads down: nothing would ever audit
           it. With --verdict, exit 1 when the audit reads down, which the daily audit
           wrapper turns into its textfile verdict; --check fails on drift, on unknown tiers
           and on a row that trails git (`git_dates.rows_left_behind`). `sync` and --check
           exit 1 when git cannot date the secrets, as in a shallow clone.
  record — set one row's `last_rotated` to a date only the operator knows, and save. The
           carry-over after a SOPS rename (`git` cannot date a renamed key past its rename)
           and the date of an app-side rotation nothing in the tree performed. `sync` writes
           only dates git holds, so without this those two would need a hand edit.

This file is the CLI. The logic each subcommand runs on lives in modules that import nothing
from here. `secrets_lib/` holds the two libraries only this tool and its generated page use:
`secret_classify` (tier by name) and `secret_registry` (sync, due dates, drift).
Beside this file are `consumers` (who holds a copy), `git_dates` (when a ciphertext last
changed) and `rotation_tools` (every process boundary, injectable).

Secret NAMES are read straight from the encrypted secrets.yml — SOPS encrypts values but
leaves keys in plaintext — so `sync` and `audit` run without an age key and are safe in CI.
No subcommand writes a secret's value: a rotation is the runbook in docs/deploy/secret-rotation.md.

Tiers (and default rotation cadence):
  assisted 365d  app-issued / coupled (app password, API key, OIDC secret) — needs an
                 app-side step; the audit reminds, rotation is a documented runbook
  internal —     app-issued, and nothing accepts it from the internet without Authelia
  external 365d  provider-managed (Cloudflare/Discord/Mullvad/SMTP/LLM keys) — mint in
                 the provider console; audit-only
  pinned   730d  MUST NOT be naively swapped (authelia storage encryption key) — needs a
                 dedicated migration command or backups/DB break
  ignore   —     not a rotatable secret (domain, usernames, static interface addresses)
"""

import argparse
import datetime as dt
from collections.abc import Sequence


from lib import secret_store
from lib.cli_help import ArgumentParser, error
from lib.exit_codes import SECRET_ROTATION_BAD_ARGS
from secrets_mgmt.consumers import HOST_PLANE, consumer_commands, tree_consumers
from secrets_mgmt.git_dates import (
    RENAMED_FROM,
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


def cmd_consumers(args: argparse.Namespace) -> int:
    """Print every role that references `args.name`, and the commands to redeploy them.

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
    print("%s — %d consuming role(s):" % (args.name, len(consumers)))
    own_file = args.name in secret_store.value_names()
    for role in sorted(consumers):
        plane = consumers[role]
        note = (
            "   [host package — operator-only host_secrets.py sync]"
            if plane == HOST_PLANE and not own_file
            else ""
        )
        print("  %-22s %s%s" % (role, plane, note))
    print("\nTo make a rotation take effect:")
    for command in consumer_commands(args.name):
        print("  %s" % command)
    return 0


def cmd_sync(_args: argparse.Namespace, tools: RotationTools) -> int:
    """Reconcile the registry with secrets.yml and git, save it, and print what changed."""
    reg = tools.load_registry()
    added, dropped, stale = sync(
        reg, tools.sops_names(), tools.today(), tools.tier_days
    )
    advanced = advance_last_rotated(reg, derived_rotation_dates(tools))
    tools.save_registry(reg)
    print(
        "sync: %d added, %d retired dropped, %d dated from git, %d stale"
        % (len(added), len(dropped), len(advanced), len(stale))
    )
    for n in added:
        print("  + %-40s %s" % (n, reg.entries[n].tier))
    for n in dropped:
        print("  - %s" % n)
    for name, old, new in advanced:
        print("  ~ %-40s %s -> %s" % (name, old, new))
    for n in stale:
        print("  ! stale (in registry, not in secrets.yml): %s" % n)
    if stale:
        print("  " + STALE_REPAIR)
    return 0


STALE_REPAIR = (
    "a stale row clears once its key is in RETIRED (scripts/secrets_mgmt/git_dates.py) and "
    "`sync` runs, or, for a rename, once `record --key <new name>` moves it"
)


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

    Exits 1 when `--check` is given and the registry is out of sync with secrets.yml, a row
    carries a tier `tier_days` has no entry for (`unknown_tiers`) or a row trails the date git
    shows for its secret (`rows_left_behind`), and 1
    when `--verdict` is given and the audit reads down — the daily audit runs under a systemd
    timer whose `Restart=on-failure` reruns it every 30 min until it exits 0
    (homelab-secret-rotation-audit.service), and its wrapper writes the exit code as
    the textfile verdict SecretRotationAuditFailed reads. Without `--verdict`, overdue secrets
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
    if getattr(args, "check", False) and missing:
        error(
            "registry out of sync with secrets.yml — run "
            "`uv run python scripts/secrets_mgmt/secret_rotation.py sync` and commit."
        )
        return 1
    if getattr(args, "check", False) and stale:
        error("stale registry rows %s: %s" % (", ".join(stale), STALE_REPAIR))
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
            "git shows a later rotation than the registry records for %s — run "
            "`uv run python scripts/secrets_mgmt/secret_rotation.py sync` and commit."
            % ", ".join(behind)
        )
        return 1
    return 0


def cmd_record(args: argparse.Namespace, tools: RotationTools) -> int:
    """Set `args.key`'s `last_rotated` to `args.last_rotated` and save the registry.

    Moves the date in EITHER direction, unlike `advance_last_rotated`, which may only clear an
    overdue. Here the operator is the evidence, and the rename carry-over moves the date
    BACKWARD on purpose: `sync` dates a renamed key to the day it ran.

    A key the registry lacks is refused (exit 2) unless it is a `RENAMED_FROM` target whose
    source row exists: then the row moves to the new name, keeping its tier and `source`,
    so a rename is three commands and no YAML edit. A date after today is refused (exit 2).
    Not the `source: record` field — that marks a value SOPS only records; this records a
    DATE, for any row.
    """
    reg = tools.load_registry()
    entries = reg.entries
    if args.last_rotated > tools.today():
        error("%s is after today (%s)" % (args.last_rotated, tools.today()))
        return SECRET_ROTATION_BAD_ARGS
    moved_from = None
    was = RENAMED_FROM.get(args.key)
    if was is not None and was in entries:
        # The source row carries the operator's tier and `source`, so it wins over a name `sync`
        # already added.
        entries[args.key] = entries.pop(was)
        moved_from = was
    if args.key not in entries:
        error(
            "%s is not in the registry — run `secret_rotation.py sync` first, or "
            "add it to RENAMED_FROM (scripts/secrets_mgmt/git_dates.py) if this is a rename"
            % args.key
        )
        return SECRET_ROTATION_BAD_ARGS
    old = entries[args.key].last_rotated
    entries[args.key].last_rotated = args.last_rotated
    tools.save_registry(reg)
    print(
        "record: %s last_rotated %s -> %s%s"
        % (
            args.key,
            old.isoformat() if old else None,
            args.last_rotated.isoformat(),
            " (row moved from %s)" % moved_from if moved_from else "",
        )
    )
    return 0


def build_parser() -> ArgumentParser:
    """The command line: one subparser per subcommand, each naming its function as `func`."""
    p = ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("sync").set_defaults(func=cmd_sync)
    pc = sub.add_parser("consumers")
    pc.add_argument("name", help="secret name, as it appears in secrets.yml")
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
        help="exit non-zero if the registry is out of sync with secrets.yml or trails its "
        "git history (CI gate)",
    )
    pa.set_defaults(func=cmd_audit)
    prec = sub.add_parser(
        "record",
        help="set one row's last_rotated to a date only the operator knows (a rename's "
        "carry-over, an app-side rotation) — unrelated to the `source: record` field",
    )
    prec.add_argument(
        "--key", required=True, help="secret name, as it appears in secrets.yml"
    )
    prec.add_argument(
        "--last-rotated",
        required=True,
        type=dt.date.fromisoformat,
        metavar="YYYY-MM-DD",
        help="the date the credential was last rotated; may be earlier than what is recorded",
    )
    prec.set_defaults(func=cmd_record)
    return p


def main(argv: Sequence[str] | None = None, tools: RotationTools | None = None) -> int:
    """Dispatch to the `sync`/`consumers`/`audit`/`record` subcommand and return its exit code."""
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
