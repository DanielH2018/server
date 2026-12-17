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
5. `no-secret-in-vars`: no Jinja string in a role's `defaults/main.yml` or in a vars file
   names a secret key. `var_aliases.py` holds the walk, and this module turns each refusal
   into a `Violation`.

Rules 1 to 4 read the rendered output. Each asserts its named member only when that member's
tag is in the render. Rule 5 reads the whole tree of defaults and vars files on every run.

No rule reads a template's syntax tree. A payload template renders in its builder's child
process, where every secret is a token, so a template that transforms a secret makes the two
builds differ and `builders/isolation.py` refuses the role. A build's Dockerfile and context
templates render in the parent, and `task_inputs.site_variables` leaves every secret out of
their variables.

The rules are enforced with no exemption list: R2's PR 9 deleted the `KNOWN_VIOLATIONS`
ratchet, so any violation fails the render. Admitting one means changing the rule itself.

`sops-manifest-entries`, the check on each role's `render_sops_manifests` list, lives in
`sops_entries.py` and is importable from here.

`docs/deploy/homelab-render.md` is the operator's page, and
`docs/archive/render/r2-secret-placeholders.md` the plan.
"""

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from lib.repo_paths import K8S_ROLES, REPO
from renderer.renderer_lib.environment import renderer_env
from renderer.renderer_lib.var_aliases import (
    secret_var_files,
    var_tag,
    vars_file_refusals,
)
from renderer.renderer_lib.sops_entries import (
    SOPS_MANIFEST_KEYS,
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
NO_SECRET_IN_VARS = "no-secret-in-vars"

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
        rule: The rule's name, such as `no-secret-in-vars`.
        tag: For rules 1 to 4, the directory under `cluster/`. For rule 5, the role whose
            defaults it is, or `vars` for an inventory file.
        file: For rules 1 to 4, the rendered file. For rule 5, the vars file's path from the
            repository root.
        site: For rules 1 to 4, the document as `Kind/name`. For rule 5, the variable and the
            form that names the key.
        key: The secret key, or the reference Flux would read.
    """

    rule: str
    tag: str
    file: str
    site: str
    key: str

    def line(self) -> str:
        return f"{self.rule}: {self.tag} {self.file} {self.site}: {self.key}"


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


# -- rule 5: the vars files ----------------------------------------------------------------


def var_violations(
    keys: Iterable[str],
    var_files: list[Path] | None = None,
    root: Path = REPO,
) -> list[Violation]:
    """Every breach of rule 5: a secret key named in a Jinja string of a vars file.

    Args:
        keys: The key names of `secrets/secrets.yml`.
        var_files: The files to read, by default each role's defaults and every vars file.
        root: The directory a violation's file path is relative to.
    """
    files = secret_var_files() if var_files is None else var_files
    refusals = vars_file_refusals(frozenset(keys), files, renderer_env(K8S_ROLES))
    return [
        Violation(
            NO_SECRET_IN_VARS,
            var_tag(path),
            path.relative_to(root).as_posix(),
            form,
            key,
        )
        for path, key, form in refusals
    ]


# -- the check -------------------------------------------------------------------------------


@dataclass
class Report:
    """The verdict of the five rules on one placeholder render.

    Attributes:
        violations: Every violation found. Any one fails the render.
        missing: Each named member that rules 1 to 4 lack, one line apiece.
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
    var_result: list[Violation] | None = None,
) -> Report:
    """Run the five rules on `render`.

    Args:
        render: A placeholder render, after all three passes.
        known_keys: The key names of `secrets/secrets.yml`.
        var_result: Rule 5's violations, when the caller has them already.
    """
    keys = list(known_keys)
    found = var_violations(keys) if var_result is None else var_result
    return Report(output_violations(render, keys) + found, output_members(render, keys))
