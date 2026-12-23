#!/usr/bin/env python3
"""cluster_vars: keep the cluster's SOPS files in step with secrets/secrets.yml (slice D3).

Flux substitutes a flux-owned role's secret placeholders from one Secret, which
kustomize-controller decrypts from the cluster file `secrets/cluster-vars.sops.env` with
a key only the cluster and the hosts hold. R2's multi-line keys travel as SOPS manifests under
`secrets/cluster-manifests/` instead. `secrets/cluster-vars.source` records, per key,
the digest of its ciphertext in `secrets.yml`, so CI can prove the files fresh without a key.

A secret with its own file, `secrets/values/<name>.sops.env` (`lib.secret_store`), has no copy
here. The bundle ships that file to Flux, so `write` drops any copy of it, and `check` reports
one that is still there.

Two modes:

  write  — OPERATOR-ONLY, because it decrypts. It decrypts `secrets.yml` and the existing
           cluster files into memory, refuses a value Flux cannot carry or that a role's
           deploy-time assert would refuse (`successor_refusals`), and refuses a new or
           changed value that Flux would publish changed where the render places it
           (`placement_problems`), or that holds a URL-reserved character where the render
           places it inside a URL, `& = +` among them after the URL's `?`
           (`url_problems`); an unchanged one only warns, since it is live. It then changes
           only what moved: `sops set` for a changed key, `sops unset` for a dropped one, a fresh
           encrypt for a manifest whose plaintext changed. A no-change run leaves every file
           byte-identical. It prints key names, never a value. A refusal adds and changes no
           file, and so does a failed encrypt: every encrypt runs into memory before the first
           write.
  check  — reads no plaintext, so CI can run it; PR D3.2c adds the test that does. It
           renders the cluster in placeholder mode and asserts the files against the render
           and against `secrets.yml`'s ciphertext (`cluster_vars_check.py` holds each
           assertion). `--no-render` runs only the assertions that need no render, the
           annotation and `type:str` checks among them; the pre-commit hook
           `cluster-vars-ciphertext` runs that. `--ciphertext-only FILE...` asserts only that
           each named SOPS file holds ciphertext, for the publish job's copies (D3.3a).

Every `sops` call that resolves a creation rule passes `--config secrets/.sops.yaml`, because
SOPS finds its config from the working directory, and the operator may run the command
from any directory.

`docs/deploy/secret-rotation.md`, *The cluster file*, is the operator's view.

Exit codes: 0 clean, or written; 1 a check failed, a value was refused, or a sops call failed;
64 a usage error.

Run: uv run python scripts/secrets_mgmt/cluster_vars.py check --no-render --base HEAD
     uv run python scripts/secrets_mgmt/cluster_vars.py write      # operator-only
"""

import json
import re
import subprocess
import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path


import yaml

from lib import secret_store, yaml_fast
from lib.cli_help import ArgumentParser
from lib.exit_codes import FAILED, OK
from lib.git import git
from lib.json_types import as_object
from lib.plain_scalar import refused as standalone_refused
from lib.repo_paths import REPO
from secrets_mgmt.cluster_vars_check import (
    FIX,
    SUBSTITUTE_OPT_OUT,
    Expected,
    ManifestEntry,
    Placement,
    SourceLine,
    Tree,
    check_tree,
    ciphertext_problems,
    is_dotenv,
    source_text,
)
from secrets_mgmt.sops_io import sops_set

Run = Callable[..., subprocess.CompletedProcess]

# Refused in a substituted value: newline, double quote, backslash, control character, and `{{`
# (opens a second Go template action in Authelia's config; one `{` passes). Empty is refused too:
# SOPS writes it into a dotenv as a plain `key=` line, which `check` fails as plaintext.
_FORBIDDEN = (
    ("nothing (SOPS leaves an empty dotenv value unencrypted)", lambda v: v == ""),
    ("a newline", lambda v: "\n" in v or "\r" in v),
    ("a double quote", lambda v: '"' in v),
    ("a backslash", lambda v: "\\" in v),
    (
        "a control character",
        lambda v: any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in v),
    ),
    # A line break Unicode defines beyond \n and \r. U+0085 is a C1 control and caught above.
    ("a Unicode line break", lambda v: "\u2028" in v or "\u2029" in v),
    ("the run `{{`", lambda v: "{{" in v),
)


# Held equal to the hashing block in authelia's configuration.yml.j2 by
# test_authelia_argon2_parameters_agree.py.
ARGON2_PARAMETERS = {"memory": 65536, "iterations": 3, "parallelism": 4}

# A 16-byte salt is 22 base64 characters and a 32-byte key 43.
ARGON2_DIGEST = re.compile(
    r"\$argon2id\$v=19\$m={memory},t={iterations},p={parallelism}".format(
        **ARGON2_PARAMETERS
    )
    + r"\$[A-Za-z0-9+/]{22}\$[A-Za-z0-9+/]{43}"
)
# The mosquitto builder prepends each user's name, so each hash is stored without one.
MOSQUITTO_HASHES = ("mqtt_password_hash", "mqtt_agent_password_hash")


class SopsFailed(RuntimeError):
    """A sops call exited non-zero. Its message names the file, never what sops printed."""


def fleet_expected(tags: list[str] | None = None) -> Expected:
    """The expectations of a placeholder render of `tags`, or of every k8s render target.

    The renderer is imported here rather than at the top, so `--no-render` and
    `--ciphertext-only` never pay for loading it.

    Raises:
        RenderError: A template fails to render.
    """
    from renderer.renderer_lib.cluster import select_tags
    from renderer.renderer_lib.placeholders import (
        Sentinels,
        documents,
        references,
        render_placeholders,
        substitution_disabled,
    )
    from renderer.renderer_lib.sops_entries import SOPS_MANIFEST_KEYS

    keys = secret_store.names()
    render = render_placeholders(select_tags(tags), keys)
    referenced = frozenset().union(*render.key_sets.values()) - SOPS_MANIFEST_KEYS
    sentinels = Sentinels(keys)
    entries = tuple(
        ManifestEntry(
            tag, entry, text, sentinels.key_set({entry: text}) & SOPS_MANIFEST_KEYS
        )
        for tag, files in sorted(render.sops_manifests.items())
        for entry, text in sorted(files.items())
        if text is not None
    )
    standalone = frozenset().union(*render.standalone.values()) & referenced
    placements = tuple(
        Placement(f"{directory}/{name} {resource}", yaml_fast.safe_load(text), held)
        for tag in render.tags
        for directory, files in sorted(tag.directories().items())
        if render.key_sets.get(directory)
        for name, rendered in sorted(files.items())
        for resource, text in documents(rendered)
        if not substitution_disabled(text)
        and (held := frozenset(references(text)) & referenced)
    )
    return Expected(referenced, standalone, entries, placements)


def git_base(tree: Tree, ref: str | None) -> Callable[[Path], str | None]:
    """A reader of each file's base version: `ref`, or the merge base with origin/master.

    The merge base is the rule `scripts/dev/pr_changed_files.sh` applies in CI. The returned
    reader gives None for a file the base does not hold.
    """
    base = (
        ref or git("merge-base", "HEAD", "origin/master", cwd=tree.root).stdout.strip()
    )

    def read(path: Path) -> str | None:
        shown = git("show", f"{base}:{tree.rel(path)}", cwd=tree.root, check=False)
        return shown.stdout if shown.returncode == 0 else None

    return read


def _sops(
    tree: Tree, args: list[str], run: Run, label: str, stdin: str | None = None
) -> str:
    """Run `sops --config <tree's .sops.yaml> <args>` and return its stdout.

    Raises:
        SopsFailed: sops exited non-zero, timed out or did not start. The message names
            `label` and carries nothing sops printed, which can hold plaintext.
    """
    try:
        return run(
            ["sops", "--config", str(tree.sops_config), *args],
            input=stdin,
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        ).stdout
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise SopsFailed(
            f"sops {args[0]} of {label} failed ({type(exc).__name__})"
        ) from None


def decrypt(tree: Tree, path: Path, run: Run) -> dict:
    """`path`'s plaintext, parsed from sops's JSON output into memory."""
    args = ["decrypt", "--output-type", "json", str(path)]
    return json.loads(_sops(tree, args, run, path.name))


def encrypt(tree: Tree, plaintext: str, target: Path, run: Run) -> str:
    """The ciphertext of `plaintext` as SOPS would write `target`, from stdin.

    `--filename-override` picks `target`'s creation rule, and nothing is written beside it.
    """
    kind = "dotenv" if is_dotenv(target) else "yaml"
    return _sops(
        tree,
        [
            "encrypt",
            "--filename-override",
            str(target),
            "--input-type",
            kind,
            "--output-type",
            kind,
            "/dev/stdin",
        ],
        run,
        target.name,
        stdin=plaintext,
    )


def value_refusals(values: dict, expected: Expected) -> list[str]:
    """Why each referenced value cannot be written, naming the key and never the value."""
    out = []
    for key in sorted(expected.keys):
        if key.startswith("sops_"):
            out.append(f"{key}: a `sops_` name, which check reads as SOPS metadata")
        elif key not in values:
            out.append(f"{key}: referenced by the render and absent from secrets.yml")
        elif isinstance(values[key], (dict, list)) or values[key] is None:
            out.append(f"{key}: not a scalar")
        else:
            text = str(values[key])
            out += [f"{key}: holds {name}" for name, hit in _FORBIDDEN if hit(text)]
            if key in expected.standalone and standalone_refused(text):
                out.append(
                    f"{key}: stands alone in a field, and Flux would read its text as "
                    "something other than a string (C3's standalone value rule)"
                )
    for entry in expected.manifests:
        for key in sorted(entry.keys - values.keys()):
            out.append(f"{key}: named by {entry.name} and absent from secrets.yml")
    placed = expected.keys.union(*(entry.keys for entry in expected.manifests))
    return out + successor_refusals(values, placed)


PLACEMENT_EXITS = (
    "Flux serialises each resource again before it substitutes, so quoting the placeholder "
    "in the template does not protect the value. Such a key can move to a SOPS manifest "
    "(`render_sops_manifests`), or the template can place it in a multi-line string, which "
    "Flux writes as a block scalar."
)


def placement_problems(values: dict, expected: Expected) -> list[tuple[str, str]]:
    """Each key whose value Flux would not publish whole where the render places it.

    Returns (key, line) pairs. A line names the key and the resource and field, never the
    value. An absent or non-scalar value is left to `value_refusals`.
    """
    from renderer.renderer_lib.flux_substitution import breakages

    out = []
    for placement in expected.placements:
        held = {
            key: str(values[key])
            for key in placement.keys
            if key in values and not isinstance(values[key], (dict, list, type(None)))
        }
        for broken in breakages(placement.document, held):
            where = placement.where
            out.append(
                (
                    broken.key,
                    f"{broken.key}: Flux's build of {where} fails on it"
                    if broken.field is None
                    else f"{broken.key}: Flux would publish {broken.field} of {where} "
                    "changed",
                )
            )
    return out


# DECIDED: a reference sits inside a URL when a `scheme://` precedes it in the same run of
# text, up to whitespace or a quote. A value there that holds a URL-reserved character is
# refused, not percent-encoded and not left to a doc: the operator's ruling of 2026-12-17.
_URL = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s\"'<>]*")
URL_RESERVED = "@:/?#%"
QUERY_RESERVED = "&=+"


def url_reserved(document: object) -> dict[str, str]:
    """Each key whose reference sits inside a URL in `document`, with the characters refused there.

    A key referenced after its URL's `?` sits in the query string, where `QUERY_RESERVED`
    breaks it as well as `URL_RESERVED`.
    """
    from renderer.renderer_lib.placeholders import references, strings

    out: dict[str, str] = {}
    for string in strings(document):
        for url in _URL.findall(string):
            for key in references(url):
                out.setdefault(key, URL_RESERVED)
            for key in references(url.partition("?")[2]):
                out[key] = URL_RESERVED + QUERY_RESERVED
    return out


def url_problems(values: dict, expected: Expected) -> list[tuple[str, str]]:
    """Each key whose value holds a URL-reserved character where the render places it in a URL.

    The app, not Flux, parses the URL, so Flux publishes such a value whole and the app reads
    the character as the URL's own syntax. Returns (key, line) pairs as `placement_problems`
    does, and leaves an absent or non-scalar value to `value_refusals`.
    """
    out = []
    for placement in expected.placements:
        for key, reserved in sorted(url_reserved(placement.document).items()):
            value = values.get(key)
            if (
                key not in placement.keys
                or value is None
                or isinstance(value, (dict, list))
            ):
                continue
            if any(char in str(value) for char in reserved):
                out.append(
                    (
                        key,
                        f"{key}: sits inside a URL in {placement.where} and holds one of "
                        f"`{' '.join(reserved)}`, which the app reads as the URL's own "
                        "syntax; rotate it to a value without them",
                    )
                )
    return out


def successor_refusals(values: dict, placed: frozenset[str]) -> list[str]:
    """The per-key refusals that succeed a deploy-time assert once D5 moves its role to Flux.

    Only a key `write` places is checked. authelia's template names the claude-ui and
    claude-agent digests only behind `authelia_k8s_manage_claude_user` and
    `authelia_k8s_manage_agent_user`, so the render places them under the same conditions the
    deploy's digest assert checks them. An absent or non-scalar key is left to
    `value_refusals`, which already refuses it. Each line names keys and never a value.
    """
    held = {
        key: str(values[key])
        for key in placed
        if key in values
        and values[key] is not None
        and not isinstance(values[key], (dict, list))
    }
    out = []
    digests = {k: v for k, v in sorted(held.items()) if k.endswith("_argon2")}
    for key, value in digests.items():
        if not ARGON2_DIGEST.fullmatch(value):
            out.append(
                f"{key}: not an argon2id digest with R3's parameters and lengths; mint it "
                "again with the procedure in docs/deploy/secret-rotation.md"
            )
        same = [k for k, v in digests.items() if v == value and k != key]
        if same:
            out.append(
                f"{key}: holds the same digest as {', '.join(same)}, so the users share "
                "one password"
            )
    for key in MOSQUITTO_HASHES:
        if ":" in held.get(key, ""):
            out.append(
                f"{key}: holds a `:`, so it is a whole mosquitto_passwd line; store "
                "only the part after the first `:`"
            )
    return out


def build_manifest(entry: ManifestEntry, values: dict) -> dict:
    """The manifest `entry` describes, with each sentinel replaced by its value as a string.

    The sentinel render is parsed first and each value placed in the parsed strings, so no
    template runs on plaintext. Every value becomes a string, so SOPS records `type:str`.

    Raises:
        ValueError: A key's sentinel appears in no `data` or `stringData` string, so the
            template transforms it and `write` cannot place the value.
    """
    from renderer.renderer_lib.placeholders import sentinel

    obj = as_object(yaml_fast.safe_load(entry.text), entry.name)
    placed = set()
    for field in ("data", "stringData"):
        section = as_object(obj.get(field) or {}, str(field))
        for name, text in section.items():
            text = str(text)
            for key in entry.keys:
                if sentinel(key) in text:
                    text = text.replace(sentinel(key), str(values[key]))
                    placed.add(key)
            section[name] = text
    if placed != entry.keys:
        raise ValueError(
            f"{entry.name}: the template does not hold {sorted(entry.keys - placed)} as "
            "plain text in a data or stringData value"
        )
    metadata = as_object(obj.setdefault("metadata", {}), f"{entry.name} metadata")
    annotations = as_object(
        metadata.setdefault("annotations", {}), f"{entry.name} annotations"
    )
    annotations[SUBSTITUTE_OPT_OUT] = "disabled"
    return obj


def write(
    tree: Tree,
    expected: Expected,
    run: Run = subprocess.run,
) -> int:
    """Bring the cluster files in line with `secrets.yml` and `expected`; return the exit code.

    Args:
        tree: The tree to read and write.
        expected: The render's expectations.
        run: The subprocess runner for every sops call; a test binds its own environment.
    """
    try:
        values = decrypt(tree, tree.secrets, run)
        current = (
            decrypt(tree, tree.cluster_file, run)
            if tree.cluster_file.is_file()
            else None
        )
    except SopsFailed as exc:
        print(f"cluster_vars write: {exc}. Nothing was written.", file=sys.stderr)
        return FAILED
    # A key with its own file has no copy here: the bundle ships that file to Flux.
    own = secret_store.value_names(tree.secrets_dir)
    if twice := sorted(own & values.keys()):
        print(
            f"cluster_vars write: {', '.join(twice)}: in secrets.yml and in "
            f"{secret_store.VALUES_PATH}. Nothing was written.",
            file=sys.stderr,
        )
        return FAILED
    expected = replace(expected, keys=expected.keys - own)
    refusals = value_refusals(values, expected)
    live, warnings, misplaced = current or {}, [], []
    flux_problems = placement_problems(values, expected)
    for key, line in flux_problems + url_problems(values, expected):
        (warnings if live.get(key) == str(values[key]) else misplaced).append(line)
    if warnings:
        print(
            "cluster_vars write: warning: these live values already break where the "
            "render places them, and this write leaves them as they are:",
            file=sys.stderr,
        )
        print("\n".join(f"  {line}" for line in warnings), file=sys.stderr)
    refusals += misplaced
    manifests: dict[Path, dict] = {}
    for entry in expected.manifests:
        try:
            manifests[tree.manifests / entry.name] = build_manifest(entry, values)
        except ValueError as exc:
            refusals.append(str(exc))
    if refusals:
        print("cluster_vars write: refused, and nothing was written:", file=sys.stderr)
        print("\n".join(f"  {line}" for line in refusals), file=sys.stderr)
    if flux_problems:
        print(PLACEMENT_EXITS, file=sys.stderr)
    if refusals:
        return FAILED
    try:
        desired = {key: str(values[key]) for key in sorted(expected.keys)}
        written = _encrypt_all(tree, desired, manifests, run)
        changed = _update_dotenv(tree, desired, current, run)
    except SopsFailed as exc:
        print(f"cluster_vars write: {exc}. No file was changed.", file=sys.stderr)
        return FAILED
    for path, text in written.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    stale = [p for p in tree.manifest_files() if p not in manifests]
    for path in stale:
        path.unlink()
    held = secret_store.parse(tree.secrets.read_text())
    # DECIDED: `.source` digests the ciphertext, so `check` proves freshness without a key, and
    # a plaintext-neutral `sops rotate` of secrets.yml rolls every pod and re-runs every verify
    # Job. The operator kept the full roll over a keyed plaintext hash; the runbook is
    # docs/deploy/secret-rotation.md, "Changing secrets.yml's recipients".
    lines = {key: SourceLine(secret_store.digest(held[key])) for key in desired}
    for entry in expected.manifests:
        for key in entry.keys:
            lines[key] = SourceLine(secret_store.digest(held[key]), entry.name)
    text = source_text(lines)
    if not tree.source.is_file() or tree.source.read_text() != text:
        tree.source.write_text(text)
    report = [f"{verb} {', '.join(names)}" for verb, names in changed if names]
    report += [f"encrypted {', '.join(p.name for p in written)}"] if written else []
    report += [f"removed {', '.join(p.name for p in stale)}"] if stale else []
    print(f"cluster_vars write: {'; '.join(report) or 'no change'}")
    return OK


def _encrypt_all(
    tree: Tree, desired: dict[str, str], manifests: dict[Path, dict], run: Run
) -> dict[Path, str]:
    """The ciphertext of each file that must be written whole, all encrypted before any write.

    The cluster file when it is absent, and each manifest that is absent or whose decrypted
    plaintext differs from the one `secrets.yml` gives.
    """
    out = {}
    if not tree.cluster_file.is_file():
        body = "".join(f"{k}={v}\n" for k, v in desired.items())
        out[tree.cluster_file] = encrypt(tree, body, tree.cluster_file, run)
    for path, obj in manifests.items():
        if path.is_file() and _without_sops(decrypt(tree, path, run)) == obj:
            continue
        text = yaml.safe_dump(obj, sort_keys=False, default_flow_style=False)
        out[path] = encrypt(tree, text, path, run)
    return out


def _without_sops(obj: dict) -> dict:
    return {k: v for k, v in obj.items() if k != "sops"}


def _update_dotenv(
    tree: Tree, desired: dict[str, str], current: dict | None, run: Run
) -> list[tuple[str, list[str]]]:
    """`sops set` each changed key and `sops unset` each dropped one on the existing file.

    Every other key keeps its ciphertext. A failure part way restores the file's bytes.

    Raises:
        SopsFailed: A set or unset failed; the file is as it was.
    """
    if current is None:
        return []
    changed = [k for k, v in desired.items() if current.get(k) != v]
    dropped = sorted(k for k in current if k not in desired)
    original = tree.cluster_file.read_bytes()
    try:
        for key in changed:
            sops_set(key, desired[key], path=str(tree.cluster_file), run=run)
        for key in dropped:
            run(
                ["sops", "unset", str(tree.cluster_file), json.dumps([key])],
                capture_output=True,
                text=True,
                check=True,
                timeout=60,
            )
    except OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired:
        tree.cluster_file.write_bytes(original)
        raise SopsFailed(
            f"sops set or unset failed on {tree.cluster_file.name}; it was restored"
        ) from None
    return [("set", changed), ("unset", dropped)]


def ciphertext_only(paths: list[Path]) -> list[str]:
    """The `ENC[` assertion alone, over SOPS files named one by one."""
    out = []
    for path in paths:
        out += ciphertext_problems(str(path), path.read_text(), is_dotenv(path))
    return out


def main(argv: list[str] | None = None, tree: Tree | None = None) -> int:
    """Parse `argv`, run the mode, and return its exit code."""
    parser = ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    sub = parser.add_subparsers(dest="mode", required=True)
    sub.add_parser("write", help="operator-only: decrypt and rewrite the cluster files")
    pc = sub.add_parser("check", help="assert the cluster files without decrypting")
    pc.add_argument(
        "--no-render",
        action="store_true",
        help="skip the assertions that need a render",
    )
    pc.add_argument(
        "--base",
        metavar="REF",
        help="compare each file with REF for the MAC proxy (default: the merge base of "
        "HEAD with origin/master)",
    )
    pc.add_argument(
        "--ciphertext-only",
        nargs="+",
        metavar="FILE",
        type=Path,
        help="assert only that each named SOPS file holds ciphertext; never a directory",
    )
    args = parser.parse_args(argv)
    tree = tree or Tree(REPO)
    if args.mode == "write":
        return write(tree, fleet_expected())
    if args.ciphertext_only:
        dirs = [str(p) for p in args.ciphertext_only if p.is_dir()]
        if dirs:
            parser.error(f"--ciphertext-only takes files, not the directories {dirs}")
        problems = ciphertext_only(args.ciphertext_only)
    else:
        expected = None if args.no_render else fleet_expected()
        problems = check_tree(tree, expected, git_base(tree, args.base))
    if problems:
        print("\n".join(problems + [FIX]), file=sys.stderr)
        return FAILED
    print("cluster_vars check: clean")
    return OK


if __name__ == "__main__":
    sys.exit(main())
