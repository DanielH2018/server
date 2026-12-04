#!/usr/bin/env python3
"""Generate the fact tables the hand-written docs transclude.

WHY FRAGMENTS. The reference pages under docs/reference/ are generated whole, so a tunable
they show is re-read from the tree on every docs-refresh run. The operations pages are
prose, and prose quotes the same tunables: a retain count, the broad-prefix classes, the
subset. Nothing regenerates those, so such figures go stale.
Moving a whole runbook into a generator would put its prose in Python; leaving it alone
leaves the tables to rot. A fragment is the seam between the two: the generator emits ONLY
the table, and the page pulls it in with a `pymdownx.snippets` include::

    --8<-- "assets/generated/fragments/longhorn-tiers.md"

The prose around it stays hand-written. mkdocs.yml enables the extension with
`check_paths: true`, so an include naming a fragment that does not exist fails the strict
build rather than rendering the include line as text.

WHAT A FRAGMENT CARRIES. No frontmatter -- a snippet is spliced into the page verbatim, so
a `---` block would render as a rule and three lines of text. The provenance is an HTML
comment on the first line, and it carries the literal `generated_from:` because that string
is how .claude/hooks/block-protected-edits.py tells a generated page from a hand-written
one. No timestamp either: docs_provenance.write_if_body_changed compares the whole file
when there is no frontmatter, and a stamp would make every run a rewrite and every cron
run a commit. When a fragment's content last changed is its git history.

STATIC PARSING ONLY, like every generator here. Role defaults and the inventory are read
through `lib.estate`, which parses the YAML and applies Ansible's precedence, and Python
constants with `ast`, never by importing the rotation tool --
it bootstraps sys.path and read the environment on import. There are two exceptions. The
k8s Renovate stance comes from `scripts/dev/k8s_autodeploy_counts.py` and the `lib.k8s_roles`
derivation it wraps, which only walk role directories and `yaml.safe_load` their defaults.
The rotation registry comes from `rotation_tools.load_registry` and `secret_registry`, the
leaves the rotation tool imports, which read nothing on import. Each is imported rather than
re-derived, so the fragment and the tool cannot disagree.

WHERE THE PIECES LIVE. `fragment_readers.py` parses the tree, `fragment_renderers.py` turns
what a reader returned into markdown, and this file holds the seam: the source paths, the
provenance header, one `_<name>()` collector per fragment, and `FRAGMENTS`. `SELF` and the
source-path constants stay here because the header bakes `SELF` into every fragment, so the
marker names the entry point a reader has to run rather than a module they cannot invoke.

Every fragment must be included by at least one page and every include must name a
fragment this script emits; scripts/docs/tests/test_gen_doc_fragments.py checks both
directions, so a fragment cannot go dead and a page cannot include a name nobody writes.

The `regen-doc-fragments` prek hook runs `--fix` on every commit that touches a source this
generator reads. It rewrites a stale fragment and exits 1 like a formatter, so the
author stages it and commits again. A plain run always exits 0: the docs-refresh cron calls
it through build_docs.py and commits whatever it wrote.

Usage::

    uv run python scripts/docs/gen_doc_fragments.py --out-dir docs/assets/generated/fragments
    uv run python scripts/docs/gen_doc_fragments.py --fix  # write, exit 1 if any was stale
"""

import re
from collections import Counter
from collections.abc import Callable

from lib.json_types import as_object
from pathlib import Path as _Path

from dev.k8s_autodeploy_counts import autodeploy_stances
from docs.fragment_readers import (
    container_udp_port,
    hosts_listing_component,
    module_constant,
    parse_jails,
)
from docs.fragment_renderers import (
    render_autodeploy_coverage,
    render_crowdsec_agent_liveness,
    DeadmanInputs,
    render_deadman_cadences,
    render_etcd_offbox_retention,
    render_fail2ban_jails,
    render_lan_addresses,
    render_longhorn_tiers,
    render_record_keys,
    render_secret_tiers,
    render_traefik_ports,
)
from docs.fragments_lib import (
    fragments_bridge,
    fragments_deploy,
    fragments_hosts,
    fragments_storage,
)
from lib import yaml_fast
from lib.cli_help import ArgumentParser
from lib.docs_provenance import write_if_body_changed
from lib.inventory_lists import (
    PI_HOST,
    PI_HOST_VARS,
    host_names,
    pi_entries_in,
)
from lib.estate import Estate
from lib.repo_paths import (
    ESTATE_VARS,
    K8S_VARS,
    K3S_HOST_CHECKS,
    K3S_SERVER,
    K8S_ROLES,
    K8S_SERVICES,
    LONGHORN_BACKUP_ROLE,
    REPO,
)
from lib.service_tiers import resolved_tier_lists
from secrets_mgmt.rotation_tools import load_registry
from secrets_mgmt.secrets_lib.secret_registry import record_names

SELF = "scripts/docs/gen_doc_fragments.py"
DEFAULT_OUT_DIR = "docs/assets/generated/fragments"

SECRET_ROTATION = REPO / "scripts/secrets_mgmt/secret_rotation.py"
SECRET_REGISTRY = REPO / "secrets/secret_rotation.yml"
PI_PEER_ROLE = K8S_ROLES / "pi-peer-backup"
REGISTRY_ROLE = K8S_ROLES / "registry"
OBSERVABILITY_ROLE = K8S_ROLES / "observability"
PI_DOCKER = REPO / "hosts" / "components" / "pi-docker"
WORKTREE_SWEEP = REPO / "hosts" / "components" / "worktree-sweep"
FAIL2BAN_CONF = (
    REPO
    / "hosts"
    / "components"
    / "fail2ban"
    / "templates"
    / "fail2ban_homelab.conf.j2"
)
TRAEFIK_ROLE = K8S_ROLES / "traefik"
WAREHOUSE_FRESHNESS = K8S_ROLES / "airflow/files/dags/homelab_warehouse/freshness.py"
K3S_SERVER_COMPONENT = REPO / "hosts" / "components" / "k3s-server" / "component.yml"


def header(sources: list[str]) -> str:
    """The first line of every fragment: provenance the hook can read, in a comment."""
    return (
        f"<!-- generated_from: {SELF} -- do not edit. Regenerated by the docs-refresh cron "
        f"from {', '.join(sources)}; change the source. -->\n"
    )


# --- the fragment set --------------------------------------------------------------------


def _longhorn() -> tuple[str, list[str]]:
    estate = Estate()
    merged = {
        **estate.role_vars(K3S_SERVER),
        **estate.role_vars(K3S_HOST_CHECKS),
        **estate.role_vars(LONGHORN_BACKUP_ROLE),
    }
    return render_longhorn_tiers(resolved_tier_lists(merged)), [
        "k8s/roles/longhorn-backup/defaults/main.yml",
        "k8s/roles/longhorn-reconcile/defaults/main.yml",
    ]


def _autodeploy_coverage() -> tuple[str, list[str]]:
    eligible, denied, not_declaring = autodeploy_stances()
    return render_autodeploy_coverage(eligible, denied, not_declaring), [
        "scripts/dev/k8s_autodeploy_counts.py",
    ]


def _crowdsec_agent_liveness() -> tuple[str, list[str]]:
    source = "k8s/roles/crowdsec/templates/node-agent-daemonset.yaml.j2"
    text = (REPO / source).read_text()
    after_probe = text[text.index("livenessProbe:") :]
    period_line = next(
        line for line in after_probe.splitlines() if "periodSeconds:" in line
    )
    period_s = int(period_line.split(":")[1].strip())
    return render_crowdsec_agent_liveness(period_s), [source]


def _etcd_offbox_retention() -> tuple[str, list[str]]:
    spec = as_object(
        yaml_fast.safe_load(K3S_SERVER_COMPONENT.read_text()), K3S_SERVER_COMPONENT.name
    )
    defaults = as_object(spec["defaults"], "k3s-server defaults")
    config = as_object(defaults["k3s_server_config"], "k3s_server_config")
    retention = int(str(config["etcd-snapshot-retention"]))
    return render_etcd_offbox_retention(retention), [
        str(K3S_SERVER_COMPONENT.relative_to(REPO))
    ]


def _traefik_ports() -> tuple[str, list[str]]:
    d = Estate().role_vars(TRAEFIK_ROLE)
    return render_traefik_ports(
        d["traefik_k8s_http_port"], d["traefik_k8s_https_port"]
    ), ["k8s/roles/traefik/defaults/main.yml"]


def deadman_inputs(estate: Estate | None = None) -> DeadmanInputs:
    """The arguments `deadman_crons` takes, read from the tree.

    Shared with the monitor-bridge expectations test, so the fragment and the test cannot read
    different sources.
    """
    estate = estate or Estate()
    return DeadmanInputs(
        k3s=estate.role_vars(K3S_HOST_CHECKS),
        pi_peer=estate.role_vars(PI_PEER_ROLE),
        registry=estate.role_vars(REGISTRY_ROLE),
        group_vars=estate.group_vars,
        host_timers={
            **estate.role_vars(PI_DOCKER),
            **estate.role_vars(WORKTREE_SWEEP),
        },
        hosts=estate.hosts(),
        docker_hosts=hosts_listing_component("pi-docker"),
        observability=estate.role_vars(OBSERVABILITY_ROLE),
        sweep_hosts=hosts_listing_component("worktree-sweep"),
        warehouse_freshness=warehouse_freshness_schedule(),
    )


def warehouse_freshness_schedule(path: _Path = WAREHOUSE_FRESHNESS) -> str:
    """The cron of Airflow's `warehouse_freshness` DAG: `HC_SCHEDULE` in its module.

    Read as text, because the module ships in the Airflow image and is not importable here.

    Raises:
      ValueError: The module holds no `HC_SCHEDULE = "..."` line.
    """
    match = re.search(r'^HC_SCHEDULE = "([^"]+)"$', path.read_text(), re.M)
    if match is None:
        raise ValueError(f"{path}: no HC_SCHEDULE line")
    return match.group(1)


def _deadman() -> tuple[str, list[str]]:
    return render_deadman_cadences(deadman_inputs()), [
        "hosts/components/k3s-host-checks/defaults/main.yml",
        "k8s/roles/pi-peer-backup/defaults/main.yml",
        "k8s/roles/registry/defaults/main.yml",
        "k8s/roles/observability/defaults/main.yml",
        "hosts/components/pi-docker/defaults/main.yml",
        "hosts/components/worktree-sweep/defaults/main.yml",
        "k8s/roles/airflow/files/dags/homelab_warehouse/freshness.py",
        "estate/vars.yml",
        "k8s/vars.yml",
        "hosts/vars.yml",
        *(f"hosts/{h}/vars.yml" for h in host_names()),
        *(
            f"hosts/{h}/package.yml"
            for h in sorted(
                {
                    *hosts_listing_component("pi-docker"),
                    *hosts_listing_component("worktree-sweep"),
                }
            )
        ),
    ]


def _fail2ban() -> tuple[str, list[str]]:
    return render_fail2ban_jails(parse_jails(FAIL2BAN_CONF.read_text())), [
        "hosts/components/fail2ban/templates/fail2ban_homelab.conf.j2"
    ]


def _lan() -> tuple[str, list[str]]:
    estate = Estate()
    group = estate.group_vars
    return render_lan_addresses(
        str(group["k3s_metallb_ingress_vip"]),
        str(group["dns_k8s_vip"]),
        container_udp_port(estate.services, "wg-easy"),
        container_udp_port(pi_entries_in(estate.own_vars(PI_HOST)), "wg-easy"),
        str(group["lan_subnet"]),
        str(group["wg_client_subnet"]),
    ), [
        ESTATE_VARS.relative_to(REPO).as_posix(),
        K8S_VARS.relative_to(REPO).as_posix(),
        K8S_SERVICES.relative_to(REPO).as_posix(),
        PI_HOST_VARS.relative_to(REPO).as_posix(),
    ]


def _secrets() -> tuple[str, list[str]]:
    return render_secret_tiers(
        as_object(module_constant(SECRET_ROTATION, "TIER_DAYS"), "TIER_DAYS"),
        Counter(e.tier for e in load_registry(SECRET_REGISTRY).entries.values()),
    ), ["scripts/secrets_mgmt/secret_rotation.py", "secrets/secret_rotation.yml"]


def _record_keys() -> tuple[str, list[str]]:
    return render_record_keys(record_names(load_registry(SECRET_REGISTRY))), [
        "secrets/secret_rotation.yml"
    ]


# name -> () -> (body, sources). The name is the file stem a page includes.
FRAGMENTS: dict[str, Callable[[], tuple[str, list[str]]]] = {
    "longhorn-tiers": _longhorn,
    "autodeploy-coverage": _autodeploy_coverage,
    "node-agent-liveness": _crowdsec_agent_liveness,
    "etcd-offbox-retention": _etcd_offbox_retention,
    "traefik-ports": _traefik_ports,
    "secret-tiers": _secrets,
    "record-keys": _record_keys,
    "deadman-cadences": _deadman,
    "fail2ban-jails": _fail2ban,
    "lan-addresses": _lan,
}

for _domain in (fragments_bridge, fragments_deploy, fragments_hosts, fragments_storage):
    _clash = set(FRAGMENTS) & set(_domain.FRAGMENTS)
    if _clash:
        raise RuntimeError(
            f"{_domain.__name__} redefines fragment(s): {sorted(_clash)}"
        )
    FRAGMENTS.update(_domain.FRAGMENTS)


def write_fragments(out_dir: _Path) -> list[str]:
    """Write every fragment whose content changed. Returns the names written."""
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for name, build in FRAGMENTS.items():
        body, sources = build()
        if write_if_body_changed(out_dir / f"{name}.md", header(sources) + body):
            written.append(name)
    return written


def main(argv: list[str] | None = None) -> int:
    """Entry point: writes every fragment and prints how many changed.

    Args:
        argv: command-line arguments, or None to use `sys.argv`.

    Returns:
        0, or 1 under `--fix` when a fragment was stale and has been rewritten.
    """
    parser = ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument(
        "--out-dir", default=DEFAULT_OUT_DIR, help="where the fragments go"
    )
    parser.add_argument(
        "--fix",
        action="store_true",
        help="exit 1 naming every fragment written (the prek hook's mode)",
    )
    args = parser.parse_args(argv)
    out_dir = _Path(args.out_dir)
    if not out_dir.is_absolute():
        out_dir = REPO / out_dir
    written = write_fragments(out_dir)
    if args.fix and written:
        print(f"gen_doc_fragments: rewrote stale fragment(s): {', '.join(written)}")
        print("  stage the rewritten fragments and commit again")
        return 1
    print(
        f"gen_doc_fragments: {len(FRAGMENTS)} fragment(s), {len(written)} written -> {out_dir}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
