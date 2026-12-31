"""The Renovate packageRules policy as a table: what each named dep resolves to.

Each row resolves one field for one dep and one update type through `_resolve_setting`, which
walks the packageRules in order the way Renovate does, so a later rule that overrides an
earlier one is what the row sees. A row with `rules` resolves against a mutated rule list
instead. Most of those rows are red halves, each showing that the rule they name, in the
place it sits, is what decides the value; a few use the mutation only to read one rule alone. Rows that share a `shares` key must resolve to one value,
which is how a lockstep group is held in one PR.

The reason behind each policy is in that rule's `description` in `renovate.json`. A guard that
needs a census or a join to another file keeps its own `test_renovate_*.py` module.

Run: uv run pytest scripts/tests/test_renovate_package_rules.py
"""

import re
from collections import defaultdict

import pytest
from _renovate import _REPO
from _renovate_rule_rows import (
    CI,
    HOST_ROWS,
    NODE_EXPORTER_RULE,
    Dep,
    Has,
    Mutation,
    Row,
    appended,
    edited,
    k8s_base_image,
    k8s_image,
    moved,
    resolve,
    shared_image,
    without,
)

# The nginx alpine digests soak 1 day; the rest of the k8s plane's digests soak 3.
NGINX = k8s_image("nginx", "freshrss", tag="alpine")
NGINX_UNPRIVILEGED = k8s_image("nginx/nginx-unprivileged", "docs", tag="alpine")
FLARESOLVERR = k8s_image("ghcr.io/flaresolverr/flaresolverr", "prowlarr", tag="v3.")
DIGEST_RULE = "Digest bumps on the k8s plane"

# A k8s image update with no release timestamp raises instead of pending forever.
QBITTORRENT = k8s_base_image(
    "lscr.io/linuxserver/qbittorrent", "qbittorrent", tag="_v2."
)
NO_TIMESTAMP_DIGESTS = [
    k8s_image("favonia/cloudflare-ddns", "cloudflare-ddns", tag="."),
]
CONFIGARR = k8s_image("ghcr.io/raydak-labs/configarr", "configarr")
NO_TIMESTAMP_VERSIONS = [
    CONFIGARR,
    k8s_image("gcr.io/go-containerregistry/crane", "flux"),
]
JELLYFIN = k8s_image("lscr.io/linuxserver/jellyfin", "jellyfin")
LSIO_VERSION_PINS = [
    JELLYFIN,
    k8s_image("lscr.io/linuxserver/freshrss", "freshrss"),
    k8s_image("lscr.io/linuxserver/speedtest-tracker", "speedtest"),
]
HOMEPAGE = k8s_image("ghcr.io/gethomepage/homepage", "homepage", tag=".")
# Version pins no row reaches; a version tag holds a dot and a channel tag like `latest` does not.
VERSION_PINS = [
    k8s_image("brandawg93/peanut", "peanut", tag="."),
    k8s_image("ghcr.io/alam00000/bentopdf-simple", "bento-pdf", tag="."),
]
# LinuxServer tag shapes the shared LinuxServer rule rejects, each with its own versioning rule.
WIREGUARD = shared_image("lscr.io/linuxserver/wireguard", tag="-r")
SPLIT_LSIO_RULES = {
    QBITTORRENT: "LinuxServer tags qBittorrent",
    WIREGUARD: "LinuxServer tags WireGuard",
}
OPTIONAL = "timestamp-optional"
POSTGRES = shared_image("postgres", tag="19.0-alpine3.24")
EXPORTARR = shared_image("ghcr.io/onedr0p/exportarr")
ALPINE = shared_image("alpine")

# The branches that chased master, with the update type each carried.
CHASED = [
    (NGINX_UNPRIVILEGED, "digest"),
    (k8s_image("lscr.io/linuxserver/prowlarr", "prowlarr"), "patch"),
    (k8s_image("ghcr.io/headlamp-k8s/headlamp", "headlamp"), "minor"),
]


IMAGE_ROWS = [
    *(
        Row(f"nginx-{d.name}-{u}-soak", d, u, "minimumReleaseAge", "1 day")
        for d in (NGINX, NGINX_UNPRIVILEGED)
        for u in ("digest", "pinDigest")
    ),
    *(
        Row(
            f"nginx-unprivileged-{u}-soak",
            NGINX_UNPRIVILEGED,
            u,
            "minimumReleaseAge",
            "7 days",
        )
        for u in ("minor", "patch")
    ),
    Row(
        "k8s-digest-outside-the-exception-soaks-3-days",
        FLARESOLVERR,
        "digest",
        "minimumReleaseAge",
        "3 days",
    ),
    Row(
        "nginx-exception-hoisted-above-the-digest-rule-soaks-3-days",
        NGINX,
        "digest",
        "minimumReleaseAge",
        "3 days",
        rules=moved("The nginx alpine digests", before=DIGEST_RULE),
    ),
    *(
        Row(f"no-timestamp-{d.name}-{u}", d, u, "minimumReleaseAgeBehaviour", OPTIONAL)
        for d in NO_TIMESTAMP_DIGESTS
        for u in ("digest", "pinDigest")
    ),
    *(
        Row(f"no-timestamp-{d.name}-{u}", d, u, "minimumReleaseAgeBehaviour", OPTIONAL)
        for d in NO_TIMESTAMP_VERSIONS
        for u in ("minor", "patch")
    ),
    Row(
        "no-timestamp-stays-required-outside-the-k8s-plane",
        Dep("vale-cli/vale", CI, "docker"),
        "minor",
        "minimumReleaseAgeBehaviour",
        None,
    ),
    Row(
        "no-timestamp-stays-required-off-the-docker-datasource",
        Dep("ruff", "k8s/roles/code-server/defaults/main.yml", "pypi"),
        "minor",
        "minimumReleaseAgeBehaviour",
        None,
    ),
    Row(
        "digest-rule-without-the-key-requires-a-timestamp",
        NO_TIMESTAMP_DIGESTS[0],
        "digest",
        "minimumReleaseAgeBehaviour",
        None,
        rules=edited(DIGEST_RULE, lambda rule: rule.pop("minimumReleaseAgeBehaviour")),
    ),
    *(
        Row(f"chased-{d.name}-{field}", d, u, field, value)
        for d, u in CHASED
        for field, value in (("automerge", True), ("rebaseWhen", "conflicted"))
    ),
    Row(
        "later-rule-resetting-rebase-when-wins",
        CHASED[1][0],
        CHASED[1][1],
        "rebaseWhen",
        "auto",
        rules=appended({"matchManagers": ["custom.regex"], "rebaseWhen": "auto"}),
    ),
    *(
        Row(
            f"{d.name}-rule-hoisted-above-the-linuxserver-rule-loses-its-tag-shape",
            d,
            "patch",
            "versioning",
            Has("[a-z]+"),
            rules=moved(rule, before="LinuxServer.io images tag"),
        )
        for d, rule in SPLIT_LSIO_RULES.items()
    ),
    *(
        Row(f"{d.name}-{u}-automerge", d, u, "automerge", False)
        for d in (JELLYFIN, HOMEPAGE, CONFIGARR)
        for u in ("major", "minor", "patch", "digest", "pinDigest")
    ),
    Row("postgres-major-enabled", POSTGRES, "major", "enabled", False),
    Row("postgres-minor-enabled", POSTGRES, "minor", "enabled", None),
    *(
        Row(f"shared-{d.name}-{u}-automerge", d, u, "automerge", automerge)
        for d, automerge in ((EXPORTARR, True), (ALPINE, False))
        for u in ("digest", "minor")
    ),
]

# A source that dates its releases is held to the soak; one with no date has no soak to pass.
DATED_RULE = "Every version bump from a source that dates its releases"
BASE_DIGEST_RULE = "A digest bump of a Docker Hub base image"
SETUP_UV = Dep(
    "astral-sh/setup-uv",
    ".github/actions/setup/action.yml",
    "github-tags",
    "action",
    "github-actions",
)
ALPINE_BASE = k8s_base_image("alpine", "valheim", tag="3.")
RADARR_BASE = k8s_base_image("lscr.io/linuxserver/radarr", "radarr")
PYTHON_BASE = k8s_base_image("python", "homelab-mcp", tag="-slim")
N8N_BASE = k8s_base_image("n8nio/n8n", "n8n", tag="stable")
DATED_ROWS = [
    *(
        Row(f"dated-{d.name}-{u}", d, u, "minimumReleaseAge", "7 days")
        for d in (SETUP_UV, ALPINE_BASE, Dep("cloudflare/pint", CI, "github-releases"))
        for u in ("major", "minor", "patch")
    ),
    *(
        Row(f"dated-{d.name}-digest", d, "digest", "minimumReleaseAge", "3 days")
        for d in (ALPINE_BASE, PYTHON_BASE)
    ),
    *(
        Row(
            f"dated-{d.name}-{u}-behaviour",
            d,
            u,
            "minimumReleaseAgeBehaviour",
            OPTIONAL,
        )
        for d in (ALPINE_BASE, PYTHON_BASE)
        for u in ("digest", "pinDigest")
    ),
    Row(
        "dated-digest-rule-without-the-key-requires-a-timestamp",
        PYTHON_BASE,
        "digest",
        "minimumReleaseAgeBehaviour",
        None,
        rules=edited(
            BASE_DIGEST_RULE, lambda rule: rule.pop("minimumReleaseAgeBehaviour")
        ),
    ),
    *(
        Row(f"undated-{d.name}-{u}", d, u, "minimumReleaseAge", None)
        for d, u in (
            (RADARR_BASE, "patch"),
            (RADARR_BASE, "digest"),
            (N8N_BASE, "digest"),
            (k8s_image("ghcr.io/autobrr/qui", "qui"), "major"),
            (PYTHON_BASE, "minor"),
        )
    ),
    Row(
        "dated-actions-without-the-rule-open-at-once",
        SETUP_UV,
        "patch",
        "minimumReleaseAge",
        None,
        rules=without(DATED_RULE),
    ),
]

# The images whose security fixes must not wait for the 7-day soak and a weekly slot.
FAST_LANE_RULE = "The fast lane"
TRAEFIK_CRDS = Dep(
    "traefik/traefik", "k8s/roles/traefik-crds/defaults/main.yml", "github-releases"
)
FAST_LANE = [
    k8s_image("authelia/authelia", "authelia"),
    k8s_image("couchdb", "livesync"),
    k8s_image("grafana/grafana", "observability"),
    k8s_image("klutchell/unbound", "pihole"),
    k8s_image("pihole/pihole", "pihole"),
    k8s_image("traefik", "traefik"),
    TRAEFIK_CRDS,
]
GRAFANA = k8s_image("grafana/grafana", "observability")
FAST_LANE_ROWS = [
    *(
        Row(f"fast-{d.name}-{u}-{field}", d, u, field, value)
        for d in FAST_LANE
        for u in ("minor", "patch")
        for field, value in (
            ("minimumReleaseAge", "1 day"),
            ("schedule", ["before 6am"]),
            ("automerge", False),
        )
    ),
    Row("fast-major-keeps-its-soak", GRAFANA, "major", "minimumReleaseAge", "7 days"),
    Row(
        "fast-without-the-rule-soaks-7-days",
        GRAFANA,
        "patch",
        "minimumReleaseAge",
        "7 days",
        rules=without(FAST_LANE_RULE),
    ),
]

# The dotfiles commit is pinned in CI's pytest-tools action and in pyproject's uv source.
DOTFILES_CI = Dep(
    "DanielH2018/dotfiles", ".github/actions/pytest-tools/action.yml", "git-refs"
)
DOTFILES_UV = Dep("claude-worktree", "pyproject.toml", "git-refs", manager="pep621")
DOTFILES_RULE = "The DanielH2018/dotfiles pin, in one PR"
DOTFILES_ROWS = [
    *(
        Row(
            f"dotfiles-{d.manager}-group",
            d,
            "digest",
            "groupName",
            Has("DanielH2018/dotfiles", "uv.lock"),
            shares="dotfiles",
        )
        for d in (DOTFILES_CI, DOTFILES_UV)
    ),
    *(
        Row(f"dotfiles-{d.manager}-{field}", d, "digest", field, value)
        for d in (DOTFILES_CI, DOTFILES_UV)
        for field, value in (
            ("schedule", ["after 2am and before 6am"]),
            ("updateNotScheduled", False),
        )
    ),
    Row(
        "dotfiles-rule-before-the-actions-rule-splits-the-pins",
        DOTFILES_CI,
        "digest",
        "groupName",
        "{{depName}}",
        rules=moved(DOTFILES_RULE, before="CI toolchain and docs-lint pins"),
    ),
]

ZENSICAL_ROWS = [
    Row(
        "zensical-opens-once-a-month",
        Dep("zensical", "pyproject.toml", "pypi", manager="pep621"),
        "patch",
        "schedule",
        ["before 6am on the first day of the month"],
    )
]
ROWS = [
    *HOST_ROWS,
    *IMAGE_ROWS,
    *DATED_ROWS,
    *FAST_LANE_ROWS,
    *DOTFILES_ROWS,
    *ZENSICAL_ROWS,
]


@pytest.mark.parametrize("row", ROWS, ids=lambda r: r.id)
def test_each_row_resolves_as_the_table_says(row: Row) -> None:
    # fact: .claude/skills/renovate-prs/SKILL.md#0. An update with no PR is still an update
    assert resolve(row) == row.expected


def split_groups(rows: list[Row], mutation: Mutation | None = None) -> dict[str, set]:
    """Each `shares` key whose rows resolve to more than one value, with the values."""
    values: dict[str, set] = defaultdict(set)
    for row in rows:
        if row.shares:
            values[row.shares].add(resolve(row._replace(rules=mutation)))
    return {key: found for key, found in values.items() if len(found) != 1}


def test_rows_sharing_a_group_resolve_to_one_value_is_clean() -> None:
    split = split_groups(ROWS)
    assert not split, f"a lockstep group splits into several PRs: {split}"


def test_rows_sharing_a_group_split_by_a_moved_rule_is_flagged() -> None:
    mutation = moved(NODE_EXPORTER_RULE, before="CI toolchain and docs-lint pins")
    assert set(split_groups(ROWS, mutation)) == {"node_exporter"}


@pytest.mark.parametrize(
    "dep",
    sorted({row.dep for row in ROWS if row.dep.tag is not None} | set(VERSION_PINS)),
    ids=lambda d: f"{d.name}@{d.file}",
)
def test_each_image_pin_still_sits_where_the_rule_looks(dep: Dep) -> None:
    """A moved pin leaves its rule matching nothing, and its rows resolving a path no pin has."""
    tag = pinned_tag(dep)
    assert tag is not None, (
        f"{dep.file} no longer pins {dep.name}; move the rule and its rows with it"
    )
    assert (dep.tag or "") in tag, (
        f"{dep.file} pins {dep.name}:{tag}, not a {dep.tag} tag"
    )


def pinned_tag(dep: Dep) -> str | None:
    """The tag of `dep`'s first pin in its file: a `FROM` line or an `_image:` key."""
    pin = f"FROM {dep.name}:" if dep.manager == "dockerfile" else f"_image: {dep.name}:"
    for line in (_REPO / dep.file).read_text().splitlines():
        if pin in line:
            return line.split(pin, 1)[1].split("@")[0]
    return None


def versioning_pattern(dep: Dep) -> re.Pattern[str]:
    versioning = resolve(
        Row(f"{dep.name}-versioning", dep, "patch", "versioning", None)
    )
    assert isinstance(versioning, str)
    return re.compile(versioning.removeprefix("regex:").replace("(?<", "(?P<"))


@pytest.mark.parametrize(
    ("dep", "tag", "offered"),
    [
        (QBITTORRENT, "5.3.1_v2.1.3-ls492", True),
        (QBITTORRENT, "6.0.0_v2.2.0-ls1", True),
        (QBITTORRENT, "5.3.1_v1.2.20-ls492", True),
        (QBITTORRENT, "5.3.1-ls10", False),
        (QBITTORRENT, "5.3.1.2-ls10", False),
        (WIREGUARD, "1.0.20260223-r0-ls132", True),
        (WIREGUARD, "1.0.20260301-r1-ls1", True),
        (WIREGUARD, "1.0.20260223-ls10", False),
        (WIREGUARD, "1.0.20260223.1-ls10", False),
    ],
)
def test_split_linuxserver_versioning_reads_only_release_tags(
    dep: Dep, tag: str, offered: bool
) -> None:
    assert bool(versioning_pattern(dep).match(tag)) is offered


def renovate_release(dep: Dep, tag: str) -> list[int]:
    """The numbers Renovate's regex versioning compares: a revision counts only beside a build."""
    match = versioning_pattern(dep).match(tag)
    assert match is not None, f"{dep.name} rejects {tag}"
    groups = match.groupdict()
    release = [int(groups.get(k) or 0) for k in ("major", "minor", "patch")]
    if groups.get("build"):
        release += [int(groups[k]) for k in ("build", "revision") if groups.get(k)]
    return release


@pytest.mark.parametrize(
    "dep",
    [QBITTORRENT, WIREGUARD, *LSIO_VERSION_PINS],
    ids=lambda d: d.name,
)
def test_a_linuxserver_rebuild_counts_as_newer(dep: Dep) -> None:
    tag = pinned_tag(dep)
    assert tag is not None, f"{dep.file} no longer pins {dep.name}"
    version, rebuild = tag.rsplit("-ls", 1)
    assert renovate_release(dep, f"{version}-ls{int(rebuild) + 1}") > renovate_release(
        dep, tag
    )


def test_qbittorrent_versioning_holds_the_libtorrent_major_as_compatibility() -> None:
    """Renovate offers only a tag whose compatibility equals the pinned one's."""
    pattern = versioning_pattern(QBITTORRENT)
    pinned = pattern.match("5.3.1_v2.1.3-ls491")
    assert pinned is not None
    assert pinned["compatibility"] == "v2"
    v1 = pattern.match("5.3.1_v1.2.20-ls491")
    assert v1 is not None
    assert v1["compatibility"] != pinned["compatibility"]
