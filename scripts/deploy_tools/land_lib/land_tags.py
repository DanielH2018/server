"""Derive deploy tags from a merged PR's own file list.

WHY NOT A SHA RANGE. A commit range after a merge covers every other session's merged work
too. Deploying somebody else's half-finished landing is not this session's to do. A PR's file
list is exactly this session's scope.

WHY A ROLE NAME IS NOT AUTOMATICALLY A TAG. Only a role with a `containers_list` entry has
one. Several roles under k8s/roles/ have no entry because other roles include them by
literal name, and a landing ends `deploy-failed` on a tag no k8s entry declares. Those roles
come out of the tags.

WHY THE COUNT ASSERTION. `gh pr view --json files` paginates at 100. A 137-file PR returns
100 entries with no error and no marker, so the derived tag list is a silent subset of what
merged -- and every downstream check reads green over it. When the returned count disagrees
with the PR's own `changedFiles`, this reports `fallback` and the caller widens to the diff
since `--since`: wider than the truth is recoverable, narrower is not.

Run: uv run pytest scripts/deploy_tools/tests/land_deploy/test_land_tags.py
"""

import re
import subprocess
import tempfile
from collections.abc import Callable, Collection, Iterable, Mapping
from enum import StrEnum
from pathlib import Path
from typing import NamedTuple

import yaml


from lib.git import extract, git, git_stdout
from lib.render_guard import (  # noqa: F401  (`service_tags_at` is read through this module)
    entry_tags,
    k8s_services,
    service_tags_at,
)
from lib import secret_store
from lib.repo_paths import REPO
from lib.role_paths import SECRETS_FILE, tag_for
from lib.yaml_fast import UnparsableYaml, parse_yaml
from renderer.renderer_lib.task_inputs import image_users
from secrets_mgmt.consumers import tree_consumers
from secrets_mgmt.stale_copies import OUTSIDE_THE_TREE, unapplied_keys

# A rotated secret's value lives in no role's template, so changed-path matching has nothing to
# match.
# Named for the rotation, not `SECRET`: CodeQL flags a constant so named as sensitive data when
# printed.
_ROTATION_NOTE = (
    "A secret changed (`secrets/secrets.yml` or `secrets/values/`), and a secret's VALUE "
    "lives in no role's template — so "
    "a rotation **maps to no deploy tag by construction**, and a consumer keeps rendering the "
    "OLD value until its own role renders again. Resolve them: `uv run python "
    "scripts/secrets_mgmt/secret_rotation.py consumers <secret>` greps the tree for who now "
    "holds a stale copy and prints the exact repair command per plane; run each printed "
    "command. To retire a key instead, follow `docs/deploy/secret-rotation.md#retiring-a-secret`: "
    "list it in `RETIRED` (`scripts/secrets_mgmt/git_dates.py`), and `secret_rotation.py sync` "
    "drops its registry row."
)

_K8S_READERS_NOTE = (
    "A k8s consumer reads a changed key through `homelab-cluster-vars`: regenerate it with "
    "`cluster_vars.py write` (operator-only), and `promote` applies it with the next bundle."
)


def declared_tags() -> set[str]:
    """Every name that selects a service, read from `k8s/services.yml`."""
    return {tag for entry in k8s_services() for tag in entry_tags(entry)}


def rotation_note(stale: Mapping[str, str], unread_additions: Collection[str]) -> str:
    """The note for the keys a landing leaves stale, or "" when none of them is owed.

    A key in `unread_additions` was added by the PR and no file reads it, so no copy of it
    exists to apply: it owes nothing, whatever `stale` says about it.
    """
    owed = {name: why for name, why in stale.items() if name not in unread_additions}
    if not owed:
        return ""
    listed = "; ".join(f"`{name}`: {why}" for name, why in owed.items())
    return f"{_ROTATION_NOTE} Left stale by this landing: {listed}."


def unread_additions(
    names: Iterable[str], old: str, deployed: str, repo: str | Path = REPO
) -> set[str]:
    """The keys in `names` that the store lacks at `old` and no file reads at `deployed`.

    A reader counts as `stale_copies.unapplied_keys` counts one: a consumer
    (`consumers.tree_consumers`) in `deployed`'s `k8s/` or `hosts/`. A key in `OUTSIDE_THE_TREE`
    has a holder outside the tree, so it is never returned.

    Raises:
        subprocess.CalledProcessError: git cannot read `old`'s store or `deployed`'s tree.
    """
    before = secret_store.ciphertexts_at(lambda *a: git(*a, cwd=repo).stdout, old)
    added = [n for n in names if n not in before and n not in OUTSIDE_THE_TREE]
    if not added:
        return set()
    with tempfile.TemporaryDirectory(prefix="land-tags-readers-") as tree:
        extract(deployed, Path(tree), ("k8s", "hosts"), repo=repo)
        return {name for name in added if not tree_consumers(name, tree)}


def plane_note(
    files: Collection[str],
    range_: str = "",
    deployed: str = "",
    /,
    *,
    read_stale: Callable[..., Mapping[str, str]] = unapplied_keys,
    repo: str | Path = REPO,
) -> str:
    """What this PR still needs a HUMAN to apply, or "" if nothing.

    A rotated secret is the one shape left. A secret's value lives in no role's template, so
    `secrets/secrets.yml` or a secret's own file derives zero tags however many roles consume
    it. `range_` is the
    PR's own `<base>..<head>`: with it, the note names only the changed keys whose copies
    the landing leaves stale (`stale_copies.unapplied_keys`), and is "" when the PR
    refreshed every copy it applies. A key the PR added that no file reads owes nothing; it
    is printed as added but unreferenced. `deployed` is the merge commit the landing
    applies, where the copies and their readers are read; it defaults to the range's head.
    `read_stale` answers the staleness question and `repo` is where git reads; a test
    replaces both.
    """
    # DECIDED: name the changed keys by comparing ciphertext across the PR's range, never by
    # decrypting. This contradicts the marker that fired on ANY change because naming the keys
    # "means decrypting": SOPS leaves an untouched value's ciphertext alone, and
    # `git_dates.rotation_evidence` reads rotations that way. Anything the range cannot
    # answer keeps the blanket note: a missing range, an unreadable side. A changed key no
    # file reads keeps it too, because a UI login is such a key; an ADDED one has no copy.
    if not any(
        path == SECRETS_FILE or path.startswith(secret_store.VALUES_PATH)
        for path in files
    ):
        return ""
    old, sep, new = range_.partition("..")
    if not (sep and old and new):
        return f"{_ROTATION_NOTE} {_K8S_READERS_NOTE}"
    try:
        stale = read_stale(old, new, deployed=deployed or None)
    except subprocess.CalledProcessError, OSError, ValueError, yaml.YAMLError:
        return f"{_ROTATION_NOTE} {_K8S_READERS_NOTE}"
    try:
        unread = unread_additions(stale, old, deployed or new, repo) if stale else set()
    except subprocess.CalledProcessError, OSError, ValueError, yaml.YAMLError:
        unread = set()
    if unread:
        print(
            "  added as a secret but read by no file, so owed nothing: "
            + ", ".join(f"`{name}`" for name in sorted(unread))
        )
    return rotation_note(stale, unread)


class DeriveSource(StrEnum):
    """Where a tag list came from, and therefore whether it can be trusted whole."""

    PR = "pr"
    FALLBACK = "fallback"


class Derivation(NamedTuple):
    """What `derive` answers: the tags, and whether the file list could be trusted."""

    tags: list[str]
    source: DeriveSource


def derive(
    files: Iterable[str],
    changed_files: int,
    declared: set[str] | None = None,
    quiet: Iterable[str] = (),
) -> Derivation:
    """(sorted tags, 'pr'|'fallback').

    'fallback' means the file list could not be trusted and the caller must widen to a SHA
    range. The tag list returned alongside it is empty on purpose: a partial list is worse
    than none, because it looks like an answer.

    A file that an image is built from also names each role that runs the image from another
    role, because the new tag rolls their pods too.

    `quiet` is `quiet_paths`'s set: a comment-only k8s `defaults/` edit renders the same
    manifests, so it deploys nothing.
    """
    files = list(files)
    if len(files) != changed_files:
        return Derivation([], DeriveSource.FALLBACK)
    declared = declared_tags() if declared is None else declared
    quiet = frozenset(quiet)
    loud = [p for p in files if p not in quiet]
    tags = {t for p in loud if (t := tag_for(p, declared))}
    tags |= {role for p in loud for role in image_users(p)} & declared
    return Derivation(sorted(tags), DeriveSource.PR)


def doc_paths(paths: Iterable[str]) -> set[str]:
    """The paths in `paths` that are documentation, which nothing renders: a `.md` only."""
    return {p for p in paths if p.endswith(".md")}


# A role's `defaults/` file: an edit that moves no content line renders the same manifests.
# `manifests` is excluded as the shared renderer.
_K8S_DEFAULTS_FILE = re.compile(
    r"^k8s/roles/(?!manifests/)[^/]+/defaults/[^/]+\.ya?ml$"
)
# A bare list item `- |` opens a block scalar too; missing it read the scalar's `#` lines as
# comments.
_BLOCK_SCALAR_HEAD = re.compile(
    r"(?::|^\s*-)(?:\s+[!&]\S+)*\s*[|>][-+0-9]*\s*(?:#.*)?$"
)


def _content_lines(text: str) -> list[str]:
    """The lines of a YAML file that carry meaning.

    Full-line comments and blank lines are dropped, except inside a block scalar, where a
    line starting with `#` is part of the string and a blank line is a newline in it. The
    scalar runs from its `key: |` line, tagged or anchored (`key: !!str |`) or not, until the next non-blank line indented no deeper
    than that key. A trailing comment on a content line is kept, so such a line reads as
    changed.
    """
    kept: list[str] = []
    scalar_indent: int | None = None
    for line in text.splitlines():
        stripped = line.strip()
        indent = len(line) - len(line.lstrip())
        if scalar_indent is not None:
            if stripped and indent <= scalar_indent:
                scalar_indent = None
            else:
                kept.append(line.rstrip())
                continue
        if not stripped or stripped.startswith("#"):
            continue
        kept.append(line.rstrip())
        if _BLOCK_SCALAR_HEAD.search(line):
            scalar_indent = indent
    return kept


def _git_show(ref: str, path: str) -> str:
    """`git show <ref>:<path>`, unstripped, because the file's own trailing newline is content."""
    return git("show", f"{ref}:{path}", cwd=REPO).stdout


def comment_only_k8s_defaults(
    paths: Iterable[str],
    old: str,
    new: str,
    show: Callable[[str, str], str] = _git_show,
) -> set[str]:
    """The k8s role `defaults/` files whose change between two refs is comments only.

    A path is quiet when its content lines match and its loaded YAML values match too. A
    path that is added, deleted or unreadable on either side is left out: the fail-safe
    direction is to keep the change, never to skip past one this did not read.
    """
    quiet: set[str] = set()
    for p in paths:
        if not _K8S_DEFAULTS_FILE.match(p):
            continue
        try:
            before, after = show(old, p), show(new, p)
        except RuntimeError, subprocess.CalledProcessError, OSError:
            continue
        if _content_lines(before) == _content_lines(after) and _same_values(
            before, after
        ):
            quiet.add(p)
    return quiet


_UNLOADABLE = object()


def _load(text: str) -> object:
    """The YAML value of `text`, or `_UNLOADABLE` when it does not load."""
    try:
        return parse_yaml(text)
    except UnparsableYaml:
        return _UNLOADABLE


def _same_values(before: str, after: str) -> bool:
    """Whether both sides load to the same YAML value.

    `_content_lines` drops a blank or `#` line inside a multi-line plain or quoted scalar,
    where it is part of the value. Loading both sides catches that. When neither side
    loads, such as a file with an unquoted Jinja expression, this is True and the line
    comparison decides alone. When only one side loads, the edit changed what loads.
    """
    old, new = _load(before), _load(after)
    return old is new or old == new


def quiet_paths(paths: list[str], range_: str) -> set[str]:
    """The paths in `paths` a landing deploys nothing for: docs, and comment-only defaults.

    Empty of comment-only paths when no range was given, or when the range is malformed, or
    when git cannot read a side of it -- every one of those keeps the path loud, which is the
    direction a wrong answer here must fall. The docs half survives all three, because it
    asks nothing of the range.

    A RANGE NARROWER THAN THE FILE LIST is the same failure wearing a valid range: a path
    changed OUTSIDE the range reads as identical on both sides, so it would come back quiet.
    So every path asked about must appear in the range's own diff, or nothing is quiet --
    the same shape as `derive`'s count assertion, and for the same reason.
    """
    docs = doc_paths(paths)
    old, sep, new = range_.partition("..")
    if not (sep and old and new):
        return docs
    try:
        covered = set(
            git_stdout(
                "diff", "--no-renames", "--name-only", f"{old}..{new}", cwd=REPO
            ).splitlines()
        )
        if not set(paths) <= covered:
            return docs
        return docs | comment_only_k8s_defaults(paths, old, new)
    except subprocess.CalledProcessError, OSError:
        return docs
