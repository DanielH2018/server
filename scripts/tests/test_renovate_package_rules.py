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
    PI_COMPOSE,
    Dep,
    Has,
    Mutation,
    Row,
    appended,
    edited,
    k8s_image,
    moved,
    resolve,
    without,
)

AUTOHEAL = Dep(
    "willfarrell/autoheal", f"{PI_COMPOSE}/autoheal/compose.yaml.j2", "docker"
)
PROXY = Dep(
    "lscr.io/linuxserver/socket-proxy",
    f"{PI_COMPOSE}/docker-proxy/compose.yaml.j2",
    "docker",
)
WG_EASY = Dep(
    "ghcr.io/wg-easy/wg-easy", f"{PI_COMPOSE}/wg-easy/compose.yaml.j2", "docker"
)
AUTOHEAL_RULE = "willfarrell/autoheal:latest"
MONTHLY = ["before 6am on the first day of the month"]
ALLOY_PI = Dep("grafana/alloy", f"{PI_COMPOSE}/alloy/compose.yaml.j2", "docker")
ALLOY_K8S = k8s_image("grafana/alloy", "loki-homelab")
PI_RULES = (
    "One PR per Pi Compose service",
    "Digest bumps to the Pi's Compose images",
    "The Pi's wg-easy pin",
    "Grafana Alloy is pinned twice",
)

# The nginx alpine digests soak 1 day; the rest of the k8s plane's digests soak 3.
NGINX = k8s_image("nginx", "freshrss", tag="alpine")
NGINX_UNPRIVILEGED = k8s_image("nginxinc/nginx-unprivileged", "docs", tag="alpine")
FLARESOLVERR = k8s_image("ghcr.io/flaresolverr/flaresolverr", "prowlarr", tag="v3.")
DIGEST_RULE = "Digest bumps on the k8s plane"

# A k8s image update with no release timestamp raises instead of pending forever.
QBITTORRENT = k8s_image("lscr.io/linuxserver/qbittorrent", "qbittorrent", tag="_v2.")
CLOUDFLARE_DDNS = k8s_image("favonia/cloudflare-ddns", "cloudflare-ddns", tag=".")
NO_TIMESTAMP_DIGESTS = [QBITTORRENT, CLOUDFLARE_DDNS]
# Version-tagged pins whose tags read under the shared LinuxServer versioning.
LSIO_VERSION_PINS = [
    k8s_image("lscr.io/linuxserver/freshrss", "freshrss", tag="-ls"),
    k8s_image("lscr.io/linuxserver/speedtest-tracker", "speedtest", tag="-ls"),
]
SONARR = k8s_image("lscr.io/linuxserver/sonarr", "sonarr", tag="develop-5.")
SONARR_RULE = "Sonarr runs the v5 beta"
NO_TIMESTAMP_VERSIONS = [
    k8s_image("lscr.io/linuxserver/bazarr", "bazarr"),
    SONARR,
    k8s_image("lscr.io/linuxserver/homeassistant", "home-assistant"),
    k8s_image("ghcr.io/raydak-labs/configarr", "configarr"),
    k8s_image("gcr.io/go-containerregistry/crane", "flux"),
    *LSIO_VERSION_PINS,
    CLOUDFLARE_DDNS,
    # A version tag holds a dot and a channel tag such as `latest` does not.
    k8s_image("ghcr.io/gethomepage/homepage", "homepage", tag="."),
    k8s_image("brandawg93/peanut", "peanut", tag="."),
    k8s_image("ghcr.io/alam00000/bentopdf", "bento-pdf", tag="."),
]
# LinuxServer tag shapes the shared LinuxServer rule rejects, each with its own versioning rule.
WIREGUARD = "lscr.io/linuxserver/wireguard"
WIREGUARD_PINS = [
    k8s_image(WIREGUARD, role, tag="-r") for role in ("qbittorrent", "slskd")
]
SPLIT_LSIO_RULES = {
    QBITTORRENT: "LinuxServer tags qBittorrent",
    WIREGUARD_PINS[0]: "LinuxServer tags WireGuard",
}
OPTIONAL = "timestamp-optional"
INFLUXDB = k8s_image("influxdb", "scrutiny")

# The branches that chased master, with the update type each carried.
CHASED = [
    (NGINX_UNPRIVILEGED, "digest"),
    (k8s_image("lscr.io/linuxserver/radarr", "radarr"), "patch"),
    (k8s_image("ghcr.io/headlamp-k8s/headlamp", "headlamp"), "minor"),
]


IMAGE_ROWS = [
    *(
        Row(f"pi-{d.name}-digest-{field}", d, "digest", field, value)
        for d in (AUTOHEAL, PROXY)
        for field, value in (
            ("automerge", True),
            ("groupName", "pi image {{depName}}"),
            ("minimumReleaseAgeBehaviour", OPTIONAL),
            ("rebaseWhen", "conflicted"),
        )
    ),
    *(
        Row(f"pi-autoheal-digest-{field}", AUTOHEAL, "digest", field, value)
        for field, value in (
            ("schedule", MONTHLY),
            ("updateNotScheduled", False),
        )
    ),
    Row(
        "pi-proxy-digest-schedule",
        PROXY,
        "digest",
        "schedule",
        None,
    ),
    Row(
        "autoheal-rule-widened-to-every-pi-service-schedules-the-proxy",
        PROXY,
        "digest",
        "schedule",
        MONTHLY,
        rules=edited(
            AUTOHEAL_RULE,
            lambda rule: rule.update(
                matchFileNames=[f"{PI_COMPOSE}/*/compose.yaml.j2"]
            ),
        ),
    ),
    *(
        Row(f"pi-wg-easy-{u}-{field}", WG_EASY, u, field, value)
        for u in ("digest", "major")
        for field, value in (("automerge", False), ("groupName", Has("(manual")))
    ),
    *(
        Row(
            f"alloy-{d.file}-{u}-group",
            d,
            u,
            "groupName",
            Has("(manual", "k8s_autodeploy: false"),
            shares="alloy",
        )
        for d in (ALLOY_PI, ALLOY_K8S)
        for u in ("digest", "minor", "major")
    ),
    *(
        Row(f"alloy-pi-{u}-automerge", ALLOY_PI, u, "automerge", False)
        for u in ("digest", "minor", "major")
    ),
    Row(
        "pi-rules-dropped-alloy-automerges",
        ALLOY_PI,
        "minor",
        "automerge",
        True,
        rules=without(*PI_RULES),
    ),
    Row(
        "pi-rules-dropped-alloy-joins-the-catch-all",
        ALLOY_PI,
        "minor",
        "groupName",
        "container images (non-major)",
        rules=without(*PI_RULES),
    ),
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
        Row(f"sonarr-{u}-{field}", SONARR, u, field, value)
        for u in ("major", "minor", "patch", "digest")
        for field, value in (
            ("automerge", False),
            ("dependencyDashboardApproval", True),
        )
    ),
    Row(
        "sonarr-rule-dropped-automerges-a-patch",
        SONARR,
        "patch",
        "automerge",
        True,
        rules=without(SONARR_RULE),
    ),
    Row(
        "sonarr-rule-hoisted-above-the-linuxserver-rule-loses-its-channel",
        SONARR,
        "patch",
        "versioning",
        Has("[a-z]+"),
        rules=moved(SONARR_RULE, before="LinuxServer.io images tag"),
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
    Row("influxdb-major-enabled", INFLUXDB, "major", "enabled", False),
    Row("influxdb-minor-enabled", INFLUXDB, "minor", "enabled", None),
    Row(
        "influxdb-minor-group",
        INFLUXDB,
        "minor",
        "groupName",
        Has("influxdb (manual", "k8s_autodeploy: false"),
    ),
    Row("influxdb-minor-automerge", INFLUXDB, "minor", "automerge", False),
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
    Row(
        "dotfiles-rule-before-the-actions-rule-splits-the-pins",
        DOTFILES_CI,
        "digest",
        "groupName",
        "{{depName}}",
        rules=moved(DOTFILES_RULE, before="CI toolchain and docs-lint pins"),
    ),
]
ROWS = [*HOST_ROWS, *IMAGE_ROWS, *DOTFILES_ROWS]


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
    sorted({row.dep for row in ROWS if row.dep.tag is not None}),
    ids=lambda d: f"{d.name}@{d.file}",
)
def test_each_image_pin_still_sits_where_the_rule_looks(dep: Dep) -> None:
    """A moved pin leaves its rule matching nothing, and its rows resolving a path no pin has."""
    lines = [
        line
        for line in (_REPO / dep.file).read_text().splitlines()
        if f"_image: {dep.name}:" in line
    ]
    assert lines, (
        f"{dep.file} no longer pins {dep.name}; move the rule and its rows with it"
    )
    tag = lines[0].split(f"_image: {dep.name}:", 1)[1].split("@")[0]
    assert (dep.tag or "") in tag, (
        f"{dep.file} pins {dep.name}:{tag}, not a {dep.tag} tag"
    )


def versioning_pattern(dep: Dep) -> re.Pattern[str]:
    versioning = resolve(
        Row(f"{dep.name}-versioning", dep, "patch", "versioning", None)
    )
    assert isinstance(versioning, str)
    return re.compile(versioning.removeprefix("regex:").replace("(?<", "(?P<"))


@pytest.mark.parametrize(
    "dep",
    [QBITTORRENT, *WIREGUARD_PINS, *LSIO_VERSION_PINS],
    ids=lambda d: f"{d.name}@{d.file}",
)
def test_each_linuxserver_pin_parses_under_its_versioning(dep: Dep) -> None:
    """A tag the versioning rejects leaves Renovate with no current version to bump from."""
    pin = next(
        line
        for line in (_REPO / dep.file).read_text().splitlines()
        if f"_image: {dep.name}:" in line
    )
    tag = pin.split(f"_image: {dep.name}:", 1)[1].split("@")[0]
    assert versioning_pattern(dep).match(tag), f"{dep.file} pins {dep.name}:{tag}"


@pytest.mark.parametrize(
    ("dep", "tag", "offered"),
    [
        (QBITTORRENT, "5.3.1_v2.1.3-ls492", True),
        (QBITTORRENT, "6.0.0_v2.2.0-ls1", True),
        (QBITTORRENT, "5.3.1_v1.2.20-ls492", True),
        (QBITTORRENT, "5.3.1-ls10", False),
        (QBITTORRENT, "5.3.1.2-ls10", False),
        (WIREGUARD_PINS[0], "1.0.20260223-r0-ls132", True),
        (WIREGUARD_PINS[0], "1.0.20260301-r1-ls1", True),
        (WIREGUARD_PINS[0], "1.0.20260223-ls10", False),
        (WIREGUARD_PINS[0], "1.0.20260223.1-ls10", False),
    ],
)
def test_split_linuxserver_versioning_reads_only_release_tags(
    dep: Dep, tag: str, offered: bool
) -> None:
    assert bool(versioning_pattern(dep).match(tag)) is offered


def test_qbittorrent_versioning_holds_the_libtorrent_major_as_compatibility() -> None:
    """Renovate offers only a tag whose compatibility equals the pinned one's."""
    pattern = versioning_pattern(QBITTORRENT)
    pinned = pattern.match("5.3.1_v2.1.3-ls491")
    assert pinned is not None
    assert pinned["compatibility"] == "v2"
    v1 = pattern.match("5.3.1_v1.2.20-ls491")
    assert v1 is not None
    assert v1["compatibility"] != pinned["compatibility"]


@pytest.mark.parametrize(
    ("tag", "offered"),
    [
        ("develop-5.0.0.3041-ls212", True),
        ("develop-5.1.0.12-ls1", True),
        ("4.0.20.3014-ls6", False),
        ("5.0.0.3041-ls1", False),
        ("develop-6.0.0.1-ls1", False),
        ("develop-version-5.0.0.3041", False),
        ("develop", False),
    ],
)
def test_sonarr_versioning_accepts_only_the_v5_develop_channel(
    tag: str, offered: bool
) -> None:
    assert bool(versioning_pattern(SONARR).match(tag)) is offered
