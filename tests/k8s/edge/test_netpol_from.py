"""Guards `netpol_from:`, the caller list a containers_list entry declares for its fence.

Two templates render the same key. netpol-baseline's `callers` builder loops over
every entry carrying it, and a role that must carry its own fence (sonarr, radarr, prowlarr,
qbittorrent, headlamp) renders it from its own template while its entry sets `netpol_role_owned: true`.
An entry whose pod label is not its own name names the label in `netpol_app`, and the fence
selects that label and takes its name. A sub-workload with no entry
of its own is a `netpol_fences: [{app, port, from}]` item on its role's entry, rendered by the
same template (freshrss -> freshrss-feed-cache), as is the fence of an entry with no `port`
(mosquitto), unless the item sets `role_owned: true` and
its role renders it (authelia -> authelia-redis). Forgetting the `netpol_role_owned`
flag renders one NetworkPolicy name from two roles, and whichever role deploys last silently
wins. Rendering neither leaves the service with no caller fence, and every listed caller is
denied by the baseline.

Asserted against the RENDERED manifests, because the loop's filter and the macro are both
Jinja: a text scan of the inventory says what was declared, not what renders.

Run: uv run pytest tests/k8s/edge/test_netpol_from.py
"""

import pytest

from _k8s_render import host_context, pod_template, rendered_docs, rendered_role_docs
from _role_census import role_dirs
from renderer.template_filters.homepage_tiles import netpol_callers
from lib import yaml_fast
from lib.json_types import as_object
from lib.render_guard import load_yaml
from lib.repo_paths import K8S_ROLES
from lib.tag_kinds import PRECHECK, VERIFY
from renderer import shadow_diff
from renderer.renderer_lib import cluster
from renderer.renderer_lib.context import load_stubs
from renderer.renderer_lib.ordering import ships_jobs

KNOWN_FENCES = {
    "crowdsec": "netpol-baseline",
    "speedtest": "netpol-baseline",
    "ical-proxy": "netpol-baseline",
    "home-assistant": "netpol-baseline",
    "karakeep": "netpol-baseline",
    "sonarr": "sonarr",
    "radarr": "radarr",
    "prowlarr": "prowlarr",
    "qbittorrent": "qbittorrent",
    "headlamp": "headlamp",
    # A `netpol_fences` item on entry `freshrss`.
    "freshrss-feed-cache": "netpol-baseline",
    # `role_owned` `netpol_fences` items, each a backend its role's pod waits on.
    "authelia-redis": "authelia",
    "karakeep-meilisearch": "karakeep",
    "karakeep-chrome": "karakeep",
}


# Named so the key's derivation cannot quietly stop reaching either renderer.
HOMEPAGE_WIDGET_FENCES = frozenset({"karma", "ical-proxy"})


def fence_name(entry: dict) -> str:
    """The pod label a fence selects, which is also the NetworkPolicy's name."""
    return entry.get("netpol_app", entry["name"])


@pytest.fixture(scope="module")
def verify_pod_labels(tmp_path_factory) -> set[str]:
    """The `app` label of every verify or precheck Job a role ships, as Flux receives it."""
    path = tmp_path_factory.mktemp("stubs") / "stubs.yml"
    assert shadow_diff.main(["stubs", "--out", str(path)]) == 0
    stubs = load_stubs(path)
    labels = set()
    roles = {
        role.name
        for role in role_dirs()
        if any(ships_jobs(role.name, kind) for kind in (VERIFY, PRECHECK))
    }
    for role in sorted(roles):
        rendered = cluster.render_tag(role, stubs)
        for name, text in [
            *rendered.kinds.get(VERIFY, {}).items(),
            *rendered.kinds.get(PRECHECK, {}).items(),
        ]:
            docs: list[dict] = [
                as_object(d, name) for d in yaml_fast.safe_load_all(text) if d
            ]
            for doc in docs:
                if name != "kustomization.yaml" and doc["kind"] == "Job":
                    labels.add(pod_template(doc)["metadata"]["labels"]["app"])
    return labels


def declared_fences() -> dict[str, dict]:
    """Each fence daniel-box's entries declare, by the policy name it renders.

    Covers an entry's own callers (`netpol_from`, plus homepage for `homepage_widget`) and
    each of its `netpol_fences` items, normalised to `{"owner", "port", "callers"}`. A fence is role-owned through the entry's
    `netpol_role_owned` or the item's `role_owned`, and its owner is then the entry's role.
    """
    fences = {}
    for e in host_context()["services"]:
        if callers := netpol_callers(e):
            fences[fence_name(e)] = {
                "owner": e["name"] if e.get("netpol_role_owned") else "netpol-baseline",
                "port": e["port"],
                "callers": callers,
            }
        for f in e.get("netpol_fences", []):
            fences[f["app"]] = {
                "owner": e["name"] if f.get("role_owned") else "netpol-baseline",
                "port": f["port"],
                "callers": f["from"],
            }
    return fences


def network_policies() -> list[tuple[str, dict]]:
    """(rendering role, doc) for every rendered NetworkPolicy."""
    return [
        (role, doc)
        for role, _template, doc in rendered_docs()
        if doc.get("kind") == "NetworkPolicy"
    ]


def doubly_rendered(policies: list[tuple[str, dict]]) -> set[tuple[str, str]]:
    """(namespace, name) of every NetworkPolicy rendered more than once, by one role or two.

    Two documents of one name in the same role are a duplicate too: `homepage_widget` on an
    entry whose role also renders a bespoke fence of that name (pihole) would make the callers
    loop render a second copy, and the last one applied would replace the bespoke fence.
    """
    counts: dict[tuple[str, str], int] = {}
    for _role, doc in policies:
        meta = doc["metadata"]
        key = (meta.get("namespace", ""), meta["name"])
        counts[key] = counts.get(key, 0) + 1
    return {key for key, n in counts.items() if n > 1}


def admitted(doc: dict) -> list[tuple[frozenset[str], frozenset[int]]]:
    """(caller apps, ports) for each ingress rule, read from `matchLabels` peers."""
    rules = []
    for rule in doc["spec"].get("ingress") or []:
        apps = frozenset(
            peer["podSelector"]["matchLabels"]["app"]
            for peer in rule.get("from") or []
            if "app" in ((peer.get("podSelector") or {}).get("matchLabels") or {})
        )
        ports = frozenset(p["port"] for p in rule.get("ports") or [])
        rules.append((apps, ports))
    return rules


def test_each_homepage_widget_entry_admits_homepage():
    """Non-vacuity for `homepage_widget`: the test below checks only fences the census finds."""
    fences = declared_fences()
    assert {
        n for n in HOMEPAGE_WIDGET_FENCES if "homepage" in fences[n]["callers"]
    } == (HOMEPAGE_WIDGET_FENCES)


def repeated_baseline_peers(
    baseline: dict, policies: list[dict], exempt: set[str]
) -> set[str]:
    """The names of the policies that admit a peer the namespace baseline already admits.

    The baseline names no port, so such a peer grants nothing. A policy that selects an exempt
    pod is not under the baseline, so it needs its own peers.
    """
    admitted_already = baseline["spec"]["ingress"][0]["from"]
    return {
        doc["metadata"]["name"]
        for doc in policies
        if doc["metadata"].get("namespace") == baseline["metadata"]["namespace"]
        and doc["metadata"]["name"] != baseline["metadata"]["name"]
        and doc["spec"]["podSelector"].get("matchLabels", {}).get("app") not in exempt
        for rule in doc["spec"].get("ingress") or []
        for peer in rule.get("from") or []
        if peer in admitted_already
    }


def test_no_fence_repeats_a_baseline_peer():
    policies = [doc for _role, doc in network_policies()]
    (baseline,) = [d for d in policies if d["metadata"]["name"] == "baseline-ingress"]
    defaults = load_yaml(K8S_ROLES / "netpol-baseline" / "defaults" / "main.yml")
    exempt = set(defaults["netpol_baseline_exempt_workloads"])
    assert repeated_baseline_peers(baseline, policies, exempt) == set()


def test_a_fence_repeating_a_baseline_peer_is_flagged():
    traefik = {"podSelector": {"matchLabels": {"app": "traefik"}}}

    def policy(name: str, app: str) -> dict:
        return {
            "metadata": {"name": name, "namespace": "homelab"},
            "spec": {
                "podSelector": {"matchLabels": {"app": app}},
                "ingress": [{"from": [traefik]}],
            },
        }

    baseline = policy("baseline-ingress", "")
    fences = [baseline, policy("sonarr", "sonarr"), policy("headlamp", "headlamp")]
    assert repeated_baseline_peers(baseline, fences, {"headlamp"}) == {"sonarr"}


def test_no_network_policy_renders_twice():
    assert doubly_rendered(network_policies()) == set()


def test_a_policy_rendered_by_two_roles_is_flagged():
    """The rejecting half: an entry missing `netpol_role_owned` would render twice."""
    doc = {"metadata": {"name": "sonarr", "namespace": "homelab"}}
    policies = [
        ("sonarr", doc),
        ("netpol-baseline", doc),
        ("radarr", {"metadata": {"name": "radarr", "namespace": "homelab"}}),
    ]
    assert doubly_rendered(policies) == {("homelab", "sonarr")}


def test_each_entry_renders_one_fence_from_its_owner_admitting_its_callers():
    """The list on the entry is what renders, on the entry's port, from the expected role."""
    rendered = {
        doc["metadata"]["name"]: (role, doc) for role, doc in network_policies()
    }
    for name, fence in declared_fences().items():
        assert name in rendered, f"{name} declares a fence but no policy renders"
        role, doc = rendered[name]
        owner = fence["owner"]
        assert role == owner, f"{name}'s fence renders from {role}, expected {owner}"
        assert doc["spec"]["podSelector"] == {"matchLabels": {"app": name}}
        assert admitted(doc) == [
            (frozenset(fence["callers"]), frozenset({fence["port"]}))
        ]
    for name, owner in KNOWN_FENCES.items():
        assert rendered[name][0] == owner


def _configmap_pod_labels(doc) -> set[str]:
    """The `app` label of each `kind: Pod` document a ConfigMap carries as a value.

    Airflow's KubernetesExecutor starts its task pods from such a template, so their label
    appears in no rendered workload.
    """
    if doc.get("kind") != "ConfigMap":
        return set()
    labels = set()
    for value in (doc.get("data") or {}).values():
        if "kind: Pod" not in value:
            continue
        embedded: dict = as_object(yaml_fast.safe_load(value), "embedded Pod")
        app = ((embedded.get("metadata") or {}).get("labels") or {}).get("app")
        if embedded.get("kind") == "Pod" and app:
            labels.add(app)
    return labels


@pytest.fixture(scope="module")
def pod_labels(verify_pod_labels) -> set[str]:
    """The `app` label of every pod the manifests and the verify Jobs render."""
    docs = [doc for _role, _template, doc in rendered_docs()]
    labels = {
        (pod_template(doc).get("metadata") or {}).get("labels", {}).get("app")
        for doc in docs
    }
    for doc in docs:
        labels |= _configmap_pod_labels(doc)
    return verify_pod_labels | labels


def test_every_caller_is_a_label_some_rendered_pod_carries(pod_labels):
    """A caller naming no pod admits nothing, and the real caller stays denied."""
    unknown = {
        (name, caller)
        for name, fence in declared_fences().items()
        for caller in fence["callers"]
        if caller not in pod_labels
    }
    assert unknown == set()


def test_every_bespoke_policy_peer_is_a_label_some_rendered_pod_carries(pod_labels):
    """A same-namespace peer naming no pod admits nothing, and is a grant its workload outlived."""
    peers = {
        (doc["metadata"]["name"], peer["podSelector"]["matchLabels"]["app"])
        for _role, _template, doc in rendered_role_docs("netpol-baseline")
        if doc.get("kind") == "NetworkPolicy"
        for rule in doc["spec"].get("ingress") or []
        for peer in rule.get("from") or []
        if "namespaceSelector" not in peer
        and "app" in (peer.get("podSelector") or {}).get("matchLabels", {})
    }
    # Named so the walk cannot go empty and pass on nothing.
    assert {
        ("loki-homelab", "alloy"),
        ("mosquitto", "blackbox-exporter"),
        ("nut", "blackbox-exporter"),
    } <= peers
    assert {peer for peer in peers if peer[1] not in pod_labels} == set()
