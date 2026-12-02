"""The census row holding every `docs/...md` path the tree names to a tracked page."""

from functools import cache
from types import MappingProxyType

from _row_table import Census, Subject, tracked
from lib.facts.citations import docs_path_mentions

# A page here records the tree as it stood, or renders text this repo does not own.
_HISTORY_OR_FOREIGN = (
    "docs/archive/",
    "docs/reference/backlog.md",
)
# A shipped file names a page that moved in ADR-0044's reorganisation, and rewriting the comment
# changes what it renders. Each entry leaves when its own landing repoints it.
_REPOINT = "A page it names moved; repointing the comment "

_BINARY = (".png", ".jpg", ".svg", ".ico", ".woff", ".woff2", ".gz", ".age")


@cache
def _tracked_paths() -> frozenset[str]:
    return frozenset(tracked())


def _resolves(mention: str) -> bool:
    """A root page, or a page under a role's own `docs/` that the mention is a suffix of."""
    paths = _tracked_paths()
    return mention in paths or any(p.endswith("/" + mention) for p in paths)


def _corpus() -> list[str]:
    return [
        rel
        for rel in tracked()
        if not rel.startswith(_HISTORY_OR_FOREIGN)
        and not rel.endswith(_BINARY)
        and "tests" not in rel.split("/")
        and rel != "scripts/dev/affected_tests.json"
    ]


def _dead(subject: Subject) -> list[str]:
    return [m for m in docs_path_mentions(subject.text) if not _resolves(m)]


DOCS_MENTIONS_RESOLVE = Census(
    name="docs-path-mentions-resolve",
    reason=(
        "Moving a docs page breaks every `docs/<page>.md` that names it, in a CLAUDE.md, a "
        "skill, a comment or a script, and the relative-link, nav and `file:line` guards "
        "see none of those. A mention resolves to a tracked page at the repo root or under a "
        "role's own `docs/`. Test files are skipped because their fixtures name pages that "
        "never exist, and a test that reads a real page fails on its own when the page moves."
    ),
    files=_corpus,
    offence=_dead,
    red=(Subject("CLAUDE.md", "see `docs/no-such-page.md` first\n"),),
    green=(
        Subject("CLAUDE.md", "see `docs/deploy/deploying.md` first\n"),
        Subject("a.py", "# per docs/platform.md, the role's own page\n"),
        Subject("a.md", "every `docs/*.md` page and `docs/<page>.md`\n"),
    ),
    min_matches=1000,
    must_find=frozenset({"CLAUDE.md"}),
    allow=MappingProxyType(
        {
            "k8s/roles/autofix-bridge/files/autofix.py": _REPOINT
            + "restarts autofix-bridge.",
            "k8s/roles/blackbox-exporter/files/blackbox.yml": _REPOINT
            + "restarts blackbox-exporter.",
            "k8s/roles/crowdsec/files/crowdsec_verify.py": _REPOINT
            + "restarts crowdsec and re-runs crowdsec-verify.",
            "k8s/roles/crowdsec/templates/deployment.yaml.j2": _REPOINT
            + "restarts crowdsec and re-runs crowdsec-verify.",
            "k8s/roles/game-stats/files/stats.py": _REPOINT + "restarts game-stats.",
            "k8s/roles/homepage/templates/config/services.yaml.j2": _REPOINT
            + "restarts homepage.",
            "k8s/roles/longhorn/files/patches/longhorn-storageclass.yaml": _REPOINT
            + "changes the longhorn StorageClass patch.",
            "k8s/roles/node-exporter/files/iscsi-sessions.sh": _REPOINT
            + "restarts node-exporter on every node.",
            "k8s/roles/registry/templates/verify/job.yaml.j2": _REPOINT
            + "re-runs registry-verify.",
            "k8s/roles/registry/templates/networkpolicy.yaml.j2": _REPOINT
            + "re-runs registry-verify.",
            "hosts/components/gh-quota/files/gh_quota_cli.py": _REPOINT
            + "rebuilds the daniel-box and daniel-server packages.",
            "hosts/components/gh-quota/files/gh_quota.py": _REPOINT
            + "rebuilds the daniel-box and daniel-server packages.",
            "hosts/components/hypervisor/files/bootstrap-drill-guest-run.sh": _REPOINT
            + "rebuilds the daniel-box and daniel-server packages.",
            "hosts/components/hypervisor/templates/etcd-restore-drill-vm.sh.j2": _REPOINT
            + "rebuilds the daniel-box and daniel-server packages.",
            "hosts/components/k3s-host-checks/templates/etcd-token-drift.sh.j2": _REPOINT
            + "rebuilds the daniel-box and daniel-server packages.",
            "hosts/components/loki-route-witness/loki_route_health.py": _REPOINT
            + "rebuilds the daniel-box and daniel-server packages.",
            "hosts/lib/github_rest.py": _REPOINT
            + "rebuilds the daniel-box and daniel-server packages.",
            "hosts/lib/host_package_builder.py": _REPOINT
            + "rebuilds the daniel-box and daniel-server packages.",
            "hosts/lib/reconcile_lib/ufw.py": _REPOINT
            + "rebuilds the daniel-box and daniel-server packages.",
            "scripts/backup/etcd_restore_drill.sh": _REPOINT
            + "rebuilds the daniel-box and daniel-server packages.",
            "scripts/lib/longhorn_lib/longhorn_cluster_state.py": _REPOINT
            + "rebuilds the daniel-box and daniel-server packages.",
            "scripts/lib/longhorn_lib/longhorn_skipped_volumes_logic.py": _REPOINT
            + "rebuilds the daniel-box and daniel-server packages.",
            "hosts/components/pi-compose/services/wg-easy/compose.yaml.j2": _REPOINT
            + "rebuilds the daniel-pi package, whose drop-ins restart docker, containerd or the watchdog.",
            "hosts/components/pi-docker/templates/containerd-go-runtime.conf.j2": _REPOINT
            + "rebuilds the daniel-pi package, whose drop-ins restart docker, containerd or the watchdog.",
            "hosts/components/pi-docker/templates/dockerd-go-runtime.conf.j2": _REPOINT
            + "rebuilds the daniel-pi package, whose drop-ins restart docker, containerd or the watchdog.",
            "hosts/components/pi-tuning/templates/60-homelab-pi.conf": _REPOINT
            + "rebuilds the daniel-pi package, whose drop-ins restart docker, containerd or the watchdog.",
            "hosts/components/pi-tuning/units/watchdog-dropin.conf": _REPOINT
            + "rebuilds the daniel-pi package, whose drop-ins restart docker, containerd or the watchdog.",
        }
    ),
)
