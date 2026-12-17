"""The renderer's secret checks: the five rules every placeholder render must pass (target slice R2).

`check` runs after every placeholder render, before anything is written. A violation makes
`homelab_render.py cluster` exit 1 and print the tag, the file, the document or form, and the
key.

1. `known-key`: in a directory that substitutes, every `${NAME}` that opens a Flux reference
   names a key in `secrets/secrets.yml`.
2. `no-bare-dollar-brace`: in a directory that substitutes, every `${` that opens a reference
   is a placeholder of pass 3, read as Flux reads it, each `$$` paired first. In every
   directory, no sentinel fragment remains.
3. `confined-to-secret`: a placeholder sits only in a document of `kind: Secret`, except for
   the keys in `PLACEHOLDER_ANYWHERE` and the `(key, kind)` pairs in `PLACEHOLDER_KIND_EXEMPT`.
4. `no-sops-manifest-key`: no key in `SOPS_MANIFEST_KEYS` appears as a placeholder.
5. `no-secret-expression`: in the template sources, a secret key appears only in a form that
   leaves a single-line value intact. Rule 5 reads every `.j2` under the k8s roles'
   `templates/` except `*.sh.j2`, whatever the render's tags.

Rule 5's syntax-tree walk is `jinja_uses.py`. This module gives it the sets it reads, and
turns each refusal into a `Violation`.

Rules 1 to 4 read the rendered output. Each asserts its named member only when that member's
tag is in the render. Rule 5 scans the whole tree, so its floor and its named members hold on
every run.

The rules are enforced with no exemption list: R2's PR 9 deleted the `KNOWN_VIOLATIONS`
ratchet, so any violation fails the render. Admitting one means changing the rule itself.

`sops-manifest-entries`, the check on each role's `render_sops_manifests` list, lives in
`sops_entries.py` and is importable from here. `check` runs its third clause, which reads
rule 5's result over the whole tree: no template may name a `SOPS_MANIFEST_KEYS` key.

`docs/deploy/homelab-render.md` is the operator's page, and
`docs/archive/render/r2-secret-placeholders.md` the plan.
"""

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple


from lib.repo_paths import K8S_ROLES, REPO
from renderer.renderer_lib.environment import renderer_env
from renderer.renderer_lib.jinja_aliases import scan_templates
from renderer.renderer_lib.jinja_uses import (
    Policy,
    Use,
    rule5_templates,
    template_tag,
)
from renderer.renderer_lib.var_aliases import (
    rule5_var_files,
    var_tag,
    vars_file_refusals,
)
from renderer.renderer_lib.sops_entries import (
    SOPS_MANIFEST_KEYS,
    namer_problems,
    sops_manifest_entries as sops_manifest_entries,
)
from renderer.renderer_lib.placeholders import (
    SENTINEL_PREFIX,
    PlaceholderRender,
    documents,
    references,
    substitution_disabled,
)

KNOWN_KEY = "known-key"
NO_BARE_DOLLAR_BRACE = "no-bare-dollar-brace"
CONFINED_TO_SECRET = "confined-to-secret"
NO_SOPS_MANIFEST_KEY = "no-sops-manifest-key"
NO_SECRET_EXPRESSION = "no-secret-expression"

# The repo filters that place an argument into their output unchanged. Rule 5 accepts a secret
# key as an argument to a member, and refuses it as an argument to any other filter, so the set
# is closed. A member must pass the membership test in
# `scripts/renderer/tests/secrets/test_renderer_secret_checks.py`. The set is empty: its two members,
# `homepage_href` and `authelia_service_rules`, took only `domain`, which is no longer a
# secret key, and kept as members they would accept a later secret passed to either filter.
PASSTHROUGH_FILTERS: frozenset[str] = frozenset()

# The keys rule 3 lets leave a Secret. `email` is an identifier, not a credential: it names
# the ACME and alert addresses. A key that may leave a Secret for one kind only is a
# `(key, kind)` pair, never a member here.
PLACEHOLDER_ANYWHERE = frozenset({"email"})

# The `(key, kind)` pairs rule 3 lets leave a Secret for one kind only. The member is the bucket
# placeholder in the `r2` BackupTarget's `backupTargetURL`, `s3://<bucket>@<region>/<prefix>`.
# The URL is a field of the BackupTarget, and Longhorn reads no Secret for it, so the bucket name
# has no Secret to sit in. It is the only secret-keyed part of the URL. The kind in the pair
# keeps the placeholder out of every other document: `${r2_bucket}` in a ConfigMap still fails.
# B2's bucket is plaintext inventory (`k3s_longhorn_b2_bucket`), so it needs no member.
# DECIDED: a pair and not a member of `PLACEHOLDER_ANYWHERE`, so the exemption cannot widen to
# another kind. H1.7b adds it (the H1 plan's *The backup plane and its levers*, R2's Open
# question 10).
PLACEHOLDER_KIND_EXEMPT = frozenset({("r2_bucket", "BackupTarget")})

# A case-insensitive fragment of the sentinel `HOMELAB_SECRET__K__END`. A transform that only
# partly alters a sentinel, such as `lower`, leaves it in the output.
SENTINEL_FRAGMENT = re.compile(re.escape(SENTINEL_PREFIX.rstrip("_")), re.IGNORECASE)


class Violation(NamedTuple):
    """One breach of a rule.

    Attributes:
        rule: The rule's name, such as `no-secret-expression`.
        tag: For rules 1 to 4, the directory under `cluster/`. For rule 5, the role whose
            template it is, or `shared` for a fixture outside the roles.
        file: For rules 1 to 4, the rendered file. For rule 5, the template's path from the
            repository root.
        site: For rules 1 to 4, the document as `Kind/name`. For rule 5, the form it refuses.
        key: The secret key, or the reference Flux would read.
    """

    rule: str
    tag: str
    file: str
    site: str
    key: str

    def line(self) -> str:
        return f"{self.rule}: {self.tag} {self.file} {self.site}: {self.key}"


_ROLE_TEMPLATES = "k8s/roles/{}/templates/{}"


# The fewest in-scope templates whose syntax tree names a secret key, set to the tree's count.
RULE5_FLOOR = 15


class NamedUse(NamedTuple):
    """A use rule 5 must find and accept on the real tree.

    At least `min_uses` accepted uses of `key` in `template` must each pass through `form`.
    """

    template: str
    key: str
    form: str
    min_uses: int


# The uses rule 5 must accept on the real tree, so a rule that stops matching cannot pass.
RULE5_MEMBERS = (
    NamedUse(
        _ROLE_TEMPLATES.format("home-assistant", "config/secrets.yaml.j2"),
        "google_assistant_project_id",
        "filter to_json",
        1,
    ),
)


# -- rules 1 to 4: the rendered output ------------------------------------------------------


def output_violations(
    render: PlaceholderRender, known_keys: Iterable[str]
) -> list[Violation]:
    """Every breach of rules 1 to 4 in `render`."""
    known = set(known_keys)
    found = []
    for tag in render.tags:
        for directory, files in tag.directories().items():
            key_set = render.key_sets[directory]
            for name, text in sorted(files.items()):
                for site, doc in documents(text):
                    if SENTINEL_FRAGMENT.search(doc):
                        found.append(
                            Violation(
                                NO_BARE_DOLLAR_BRACE, directory, name, site, "sentinel"
                            )
                        )
                    if not key_set or substitution_disabled(doc):
                        continue
                    found.extend(
                        Violation(rule, directory, name, site, body)
                        for body in references(doc)
                        for rule in _broken(body, site, known, key_set)
                    )
    return found


def _broken(body: str, site: str, known: set[str], keys: frozenset[str]) -> list[str]:
    """Each rule one reference `${body}` in a directory that substitutes breaks.

    Rules 3 and 4 read only a placeholder of pass 3, a reference to a key in `keys`.
    """
    rules = [KNOWN_KEY] if body not in known else []
    if body not in keys:
        return [*rules, NO_BARE_DOLLAR_BRACE]
    if body in SOPS_MANIFEST_KEYS:
        rules.append(NO_SOPS_MANIFEST_KEY)
    kind = site.partition("/")[0]
    if (
        kind != "Secret"
        and body not in PLACEHOLDER_ANYWHERE
        and (body, kind) not in PLACEHOLDER_KIND_EXEMPT
    ):
        rules.append(CONFINED_TO_SECRET)
    return rules


def _document(render: PlaceholderRender, directory: str, site: str) -> str | None:
    """The text of the document `site` in `directory`, or None when it is not there."""
    for tag in render.tags:
        for name, files in tag.directories().items():
            if name != directory:
                continue
            for text in files.values():
                for found, doc in documents(text):
                    if found == site:
                        return doc
    return None


def output_members(render: PlaceholderRender, known_keys: Iterable[str]) -> list[str]:
    """Each named member of rules 1 to 4 the render lacks, one line apiece.

    A member is asserted only when its directory is in the render, so a `--role` render of
    another tag never fails on it.
    """
    known = set(known_keys)
    missing = []
    rendered = set(render.key_sets)

    def require(
        rule: str, directory: str, site: str, holds: Callable[[str], bool], what: str
    ) -> None:
        if directory not in rendered:
            return
        doc = _document(render, directory, site)
        if doc is None or not holds(doc):
            missing.append(f"{rule}: named member gone: {what} in {directory}'s {site}")

    require(
        CONFINED_TO_SECRET,
        "traefik",
        "ConfigMap/traefik-static",
        lambda doc: "email" in references(doc),
        "${email}",
    )
    require(
        KNOWN_KEY,
        "authelia",
        "Secret/authelia-config",
        lambda doc: any(body in known for body in references(doc)),
        "a placeholder",
    )
    require(
        NO_BARE_DOLLAR_BRACE,
        "qbittorrent",
        "ConfigMap/qbittorrent-netns-reset",
        lambda doc: "$${" in doc,
        "an escaped $${",
    )
    for key in sorted(SOPS_MANIFEST_KEYS - known):
        missing.append(
            f"{NO_SOPS_MANIFEST_KEY}: {key} is in SOPS_MANIFEST_KEYS and not in "
            "secrets/secrets.yml"
        )
    return missing


# -- rule 5: the template sources ----------------------------------------------------------


@dataclass
class Rule5:
    """Rule 5 over the whole tree.

    Attributes:
        violations: Every refused use.
        naming: The templates whose tree names a secret key.
        accepted: Each accepted use, with its template's path from the repository root.
        sops_namers: `(tag, template, key)` for each `SOPS_MANIFEST_KEYS` key a template
            names, itself or through an alias.
    """

    violations: list[Violation] = field(default_factory=list)
    naming: list[str] = field(default_factory=list)
    accepted: list[tuple[str, Use]] = field(default_factory=list)
    sops_namers: list[tuple[str, str, str]] = field(default_factory=list)


def rule5(
    keys: Iterable[str],
    paths: list[Path] | None = None,
    root: Path = REPO,
    var_files: list[Path] | None = None,
) -> Rule5:
    """Run rule 5 over `paths`, by default every template it reads.

    `var_files` are the role defaults and inventory files the vars-file clause reads. They
    default to the real ones when `paths` does too, and to none otherwise.
    """
    keyset = frozenset(keys)
    env = renderer_env(K8S_ROLES)
    policy = Policy(PASSTHROUGH_FILTERS, SOPS_MANIFEST_KEYS)
    if var_files is None:
        var_files = rule5_var_files() if paths is None else []
    paths = rule5_templates() if paths is None else paths
    result = Rule5(
        [
            _rule5_violation(*r, root, var_tag)
            for r in vars_file_refusals(keyset, var_files, env)
        ]
    )
    rels = {path: path.relative_to(root).as_posix() for path in paths}
    sources = {path: path.read_text() for path in paths}
    scans = scan_templates(sources, keyset, policy, env)
    for path, scan in scans.items():
        rel = rels[path]
        if scan.names_key:
            result.naming.append(rel)
        result.sops_namers.extend(
            (template_tag(path), rel, key)
            for key in sorted(scan.keys & SOPS_MANIFEST_KEYS)
        )
        refused = [(path, u.key, u.forms[-1]) for u in scan.uses if u.refused]
        result.violations.extend(_rule5_violation(*r, root) for r in refused)
        result.accepted.extend((rel, u) for u in scan.uses if not u.refused)
    return result


def _rule5_violation(
    path: Path,
    name: str,
    form: str,
    root: Path,
    tag: Callable[[Path], str] = template_tag,
) -> Violation:
    rel = path.relative_to(root).as_posix()
    return Violation(NO_SECRET_EXPRESSION, tag(path), rel, form, name)


def rule5_members(
    result: Rule5,
    members: tuple[NamedUse, ...] = RULE5_MEMBERS,
    floor: int = RULE5_FLOOR,
) -> list[str]:
    """Each named member or floor rule 5 fails, one line apiece."""
    problems = []
    if len(result.naming) < floor:
        problems.append(
            f"{NO_SECRET_EXPRESSION}: {len(result.naming)} templates name a secret key, "
            f"under the floor of {floor}"
        )
    for member in members:
        found = sum(
            1
            for rel, use in result.accepted
            if rel == member.template
            and use.key == member.key
            and member.form in use.forms
        )
        if found < member.min_uses:
            problems.append(
                f"{NO_SECRET_EXPRESSION}: named member gone: {member.min_uses} accepted uses of "
                f"{member.key} through {member.form} in {member.template}, found {found}"
            )
    return problems


def sops_manifest_namers(result: Rule5) -> list[str]:
    """The third clause of `sops-manifest-entries` over the whole tree, one line apiece.

    Every `render_sops_manifests` entry is a file a role's builder writes, so no template may
    name a `SOPS_MANIFEST_KEYS` key, itself or through an alias.

    Args:
        result: Rule 5's result over the whole tree.
    """
    return namer_problems((template, key) for _tag, template, key in result.sops_namers)


# -- the check -------------------------------------------------------------------------------


@dataclass
class Report:
    """The verdict of the five rules on one placeholder render.

    Attributes:
        violations: Every violation found. Any one fails the render.
        missing: Each named member, floor or allowlist entry that failed, and each problem
            the third clause of `sops-manifest-entries` finds, one line apiece.
    """

    violations: list[Violation]
    missing: list[str]

    def ok(self) -> bool:
        return not (self.violations or self.missing)

    def lines(self) -> list[str]:
        lines = [
            f"secret check: violation: {v.line()}" for v in sorted(self.violations)
        ]
        lines += [f"secret check: {m}" for m in self.missing]
        return lines


def check(
    render: PlaceholderRender,
    known_keys: Iterable[str],
    rule5_result: Rule5 | None = None,
) -> Report:
    """Run the five rules on `render`.

    Args:
        render: A placeholder render, after all three passes.
        known_keys: The key names of `secrets/secrets.yml`.
        rule5_result: Rule 5's result, when the caller has it already.
    """
    keys = list(known_keys)
    result = rule5(keys) if rule5_result is None else rule5_result
    violations = output_violations(render, keys) + result.violations
    missing = output_members(render, keys) + rule5_members(result)
    missing += sops_manifest_namers(result)
    return Report(violations, missing)
