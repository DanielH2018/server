"""Three census rows over role defaults and the Longhorn queries in templates.

`test_census_rows_roles.py` runs them with its own rows.
"""

import re

from _row_table import Census, Subject, text_lacks, tracked

_ROLE_DEFAULTS = "k8s/roles/*/defaults/main.yml"

# Mirrors renovate.json's k8s-defaults `matchStrings` entry: repo, tag, optional digest, so a
# pin one of them can see is a pin the other can see too.
_IMAGE = re.compile(
    r"^\s*(?P<var>[a-z0-9_]*_image):\s*[\"']?"
    r"(?P<repo>[^:\s\"'@]+):(?P<tag>[^\s\"'@]+)"
    r"(?:@(?P<digest>sha256:[a-f0-9]+))?[\"']?"
)


def _image_pins(subject: Subject) -> list[re.Match[str]]:
    return [
        m
        for line in subject.text.splitlines()
        if not line.lstrip().startswith("#") and (m := _IMAGE.match(line))
    ]


_DIGEST = "@sha256:" + "a" * 64

_IMAGE_PINS_CARRY_A_DIGEST = Census(
    name="every-external-image-pin-carries-a-digest",
    reason=(
        "A tag is mutable: the publisher can re-push it, so the bytes a run validates are not "
        "the bytes a later run pulls, which weakens a `--dry-run`, a rollback digest and an "
        "image a promotion records as pinned. Base images (`alpine:3.24`, "
        "`python:3.14-alpine`) name a patch stream and are re-pushed routinely. Renovate adds "
        "digests itself (`pinDigests` on the k8s-defaults manager), so a bare pin is one it "
        "could not see or was told to skip, and one it skips carries a digest moved by hand. "
        "The tag stays beside the digest (`repo:tag@sha256:...`): the manager captures "
        "`currentDigest` as an optional group after `currentValue`, so a bare `repo@sha256:` "
        "freezes the pin. The selector is the files that manager reads, so a pin this row "
        "covers is one Renovate can bump."
    ),
    files=lambda: tracked(_ROLE_DEFAULTS, "k8s/vars.yml"),
    offence=lambda s: [
        f"{m.group('var')}: {m.group('repo')}:{m.group('tag')} carries no digest"
        for m in _image_pins(s)
        if not m.group("digest")
    ],
    red=(
        Subject("a.yml", "seed_volume_image: alpine:3.24"),
        Subject("a.yml", "k8s_python_image: python:3.14-alpine"),
        Subject("a.yml", "karakeep_k8s_chrome_image: zenika/alpine-chrome:124  # note"),
        Subject("a.yml", '  docs_k8s_image: "nginxinc/nginx-unprivileged:1.29-alpine"'),
        Subject("a.yml", "authelia_k8s_image: authelia/authelia:4.39.20"),
    ),
    green=(
        Subject("a.yml", f"seed_volume_image: alpine:3.24{_DIGEST}"),
        Subject(
            "a.yml",
            f"karakeep_k8s_chrome_image: zenika/alpine-chrome:124{_DIGEST}  # ok",
        ),
        Subject("a.yml", f"authelia_k8s_image: authelia/authelia:4.39.20{_DIGEST}"),
        Subject("a.yml", "# seed_volume_image: alpine:3.24"),
    ),
    count=lambda s: len(_image_pins(s)),
    min_matches=21,
    must_find=frozenset({"k8s/vars.yml", "k8s/roles/traefik/defaults/main.yml"}),
)


_OBS_EXEMPT_EMPTY = "netpol_baseline_obs_exempt_workloads: []"

_OBSERVABILITY_EXEMPT_SET_IS_EMPTY = Census(
    name="netpol-baseline-observability-exempt-set-is-empty",
    reason=(
        "An exemption in observability's expected set leaves a pod fenced by nothing, or by "
        "only its homelab-caller grant, which cuts prometheus's, loki's and alertmanager's "
        "in-namespace callers (the defaults file's comment on the variable has why). The "
        "live gate is the `exempt` check of the `netpol-baseline-verify` Job, which "
        "`k8s/roles/netpol-baseline/tests/test_netpol_baseline_flux_gates.py` pins."
    ),
    files=lambda: tracked("k8s/roles/netpol-baseline/defaults/main.yml"),
    offence=text_lacks(_OBS_EXEMPT_EMPTY, "sets observability's exempt set to []"),
    red=(Subject("a.yml", "netpol_baseline_obs_exempt_workloads: [prometheus]\n"),),
    green=(Subject("a.yml", f"{_OBS_EXEMPT_EMPTY}\n"),),
)

# `kubectl get <plural>.longhorn.io`, capturing which resource the pipeline reads.
_LONGHORN_GET = re.compile(r"\bget\s+([a-z]+)\.longhorn\.io\b")
_READS_VOLUMENAME = re.compile(r"\.status\.volumeName\b")


def _code_lines(subject: Subject) -> list[tuple[int, str]]:
    return [
        (n, line)
        for n, line in enumerate(subject.text.splitlines(), 1)
        if not line.lstrip().startswith("#")
    ]


def _volume_cr_volumename_reads(subject: Subject) -> list[str]:
    """Each `.status.volumeName` read under a non-Backup Longhorn `get`, by line.

    A read with no preceding `get ...longhorn.io` is not flagged: the row cannot attribute
    it, and guessing would fire on unrelated code.
    """
    hits = []
    resource = None
    for n, line in _code_lines(subject):
        if found := _LONGHORN_GET.search(line):
            resource = found.group(1)
        if _READS_VOLUMENAME.search(line) and resource not in (None, "backups"):
            hits.append(f"line {n}: .status.volumeName read off {resource}.longhorn.io")
    return hits


_ONLY_A_BACKUP_QUERY_READS_VOLUMENAME = Census(
    name="only-a-backup-query-reads-status-volumename",
    reason=(
        "Longhorn puts `.status.volumeName` on Backup CRs, not Volume CRs. Read off a Volume "
        "it yields null, which compares equal to nothing, so the filter silently matches an "
        "empty set (`longhorn-restore-drill.sh.j2` records the night it did). The nearest "
        "preceding `get <resource>.longhorn.io` names the resource a pipeline reads. Comment "
        "lines are skipped, because the prose explaining this trap mentions the field. Use "
        "`.metadata.name` for a Volume."
    ),
    files=lambda: tracked("k8s/*.j2", "k8s/*.yml", "estate/*.yml"),
    offence=_volume_cr_volumename_reads,
    red=(
        Subject(
            "a.sh.j2",
            "VOLS=$($KUBECTL get volumes.longhorn.io -o json \\\n"
            "  | jq '[.items[] | select(.status.volumeName == $v)]')\n",
        ),
        Subject(
            "a.sh.j2",
            "A=$($KUBECTL get backups.longhorn.io -o json | jq '.items[].status.volumeName')\n"
            "B=$($KUBECTL get volumes.longhorn.io -o json | jq '.items[].status.volumeName')\n",
        ),
    ),
    green=(
        Subject(
            "a.sh.j2",
            "BACKED=$($KUBECTL get backups.longhorn.io -o json \\\n"
            "  | jq '[.items[] | .status.volumeName]')\n",
        ),
        Subject(
            "a.sh.j2",
            "VOLS=$($KUBECTL get volumes.longhorn.io -o json \\\n"
            "  # .metadata.name, NOT .status.volumeName\n"
            "  | jq '[.items[] | .metadata.name]')\n",
        ),
        Subject("a.sh.j2", 'echo "{{ item.status.volumeName }}"\n'),
    ),
    # A file holding a Longhorn `get` is a member: the row reads what those pipelines read.
    count=lambda s: sum(1 for _, line in _code_lines(s) if _LONGHORN_GET.search(line)),
    must_find=frozenset(
        {"k8s/roles/longhorn-restore-drill/templates/longhorn-restore-drill.sh.j2"}
    ),
)

DEFAULTS_AND_INVENTORY_ROWS = (
    _IMAGE_PINS_CARRY_A_DIGEST,
    _OBSERVABILITY_EXEMPT_SET_IS_EMPTY,
    _ONLY_A_BACKUP_QUERY_READS_VOLUMENAME,
)
