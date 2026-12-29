"""The storage rules' literals that another file declares equal that file's value.

`files/rules/storage.yaml` is plain YAML, so each threshold is a literal. A threshold of the
rule's own carries its reason as a `DECIDED:` marker in the rules file. The tests here hold the
literals another file owns: the Longhorn state allow-list, valheim's transient, jellyfin's
snapshot cap and k3s-host-checks' disk floor, plus the claims the fullness page must not drop.

Run: uv run pytest tests/services/alert_rules/test_storage_rule_literals.py
"""

import re
from pathlib import Path

import pytest
from _helpers import K8S_ROLES, load_defaults
from _role_census import role_dirs
from lib import yaml_fast
from lib.json_types import as_object
from lib.repo_paths import K3S_HOST_CHECKS_DEFAULTS, builder_files

import k3s_gates

RULES = K8S_ROLES / "observability" / "files" / "rules" / "storage.yaml"
GIB = 1024**3


def safe_robustness() -> str:
    """The `a|b` regex of SAFE_ROBUSTNESS, the allow-list the k3s gates and the rule share."""
    return "|".join(sorted(k3s_gates.SAFE_ROBUSTNESS))


def rules_by_name(text: str) -> dict[str, dict]:
    """The storage group's rules, keyed by alert name."""
    doc: dict = as_object(yaml_fast.safe_load(text), "rules")
    [group] = doc["groups"]
    return {rule["alert"]: rule for rule in group["rules"]}


def allow_list_problems(text: str) -> list[str]:
    """`LonghornVolumeDegraded` must skip exactly the states SAFE_ROBUSTNESS names."""
    fragment = f'state!~"{safe_robustness()}"'
    if fragment in rule_expr("LonghornVolumeDegraded", text):
        return []
    return [f"LonghornVolumeDegraded: expr lacks `{fragment}`"]


def test_the_degraded_rule_skips_the_states_the_k3s_gates_call_safe():
    assert allow_list_problems(RULES.read_text()) == []


def rule_expr(alert: str, text: str | None = None) -> str:
    rules = rules_by_name(RULES.read_text() if text is None else text)
    return " ".join(rules[alert]["expr"].split())


def role_default(role: str, name: str) -> str:
    """A role default read as text, so a value that moves into a template fails loudly."""
    text = (K8S_ROLES / role / "defaults" / "main.yml").read_text()
    match = re.search(rf"^{name}:\s*(\S+)\s*$", text, re.M)
    assert match, f"{role} no longer declares {name} as a plain value"
    return match.group(1)


def valheim_floor_problems(text: str) -> list[str]:
    """The tree-derived half, by NAME: the valheim role declares the transient its updater
    stages, and `PVCBelowFreeFloor` must carry that claim and number. The rule's `DECIDED:`
    marker says why the floor is the transient rather than a gap under the percentage.
    """
    claim = role_default("valheim", "valheim_k8s_server_claim")
    transient = int(
        role_default("valheim", "valheim_k8s_server_update_transient_bytes")
    )
    expr = rule_expr("PVCBelowFreeFloor", text)
    problems = [
        f"PVCBelowFreeFloor: expr lacks `{fragment}`"
        for fragment in (f'persistentvolumeclaim="{claim}"', f"< {transient}")
        if fragment not in expr
    ]
    # The floor must be reachable: a transient larger than the claim would page forever.
    size = re.fullmatch(r"(\d+)Gi", role_default("valheim", "valheim_k8s_server_size"))
    assert size, "valheim_k8s_server_size is no longer a plain Gi value"
    if transient >= int(size.group(1)) * GIB:
        problems.append("the transient does not fit in the claim")
    return problems


def test_the_valheim_floor_is_the_roles_own_transient():
    assert valheim_floor_problems(RULES.read_text()) == []


def snapshot_limit_writers(roles_dir: Path = K8S_ROLES) -> set[str]:
    """The k8s roles whose shipped code names `snapshotMaxSize`, the field a limit is written to.

    The field name, not a patch payload, so a write in another syntax is found too.
    """
    return {
        role.name
        for role in role_dirs(roles_dir)
        for path in (
            *builder_files(role),
            *role.glob("files/**/*.py"),
            *role.glob("templates/**/*.j2"),
        )
        if "snapshotMaxSize" in path.read_text()
    }


def test_only_the_reconcile_job_writes_a_snapshot_limit():
    """A role that caps a volume itself would miss the claim list the alerts are held to."""
    assert snapshot_limit_writers() == {"longhorn-reconcile"}


def test_a_second_role_writing_a_snapshot_limit_is_flagged(tmp_path):
    (tmp_path / "widget" / "files").mkdir(parents=True)
    (tmp_path / "widget" / "files" / "cap.py").write_text(
        'BODY = {"spec": {"snapshotMaxSize": "1"}}\n'
    )
    assert snapshot_limit_writers(tmp_path) == {"widget"}


def capped_claims() -> list[str]:
    """The claim names the longhorn-reconcile job holds a snapshot limit on."""
    claims = load_defaults(K8S_ROLES / "longhorn-reconcile")[
        "longhorn_reconcile_k8s_snapshot_limit_claims"
    ]
    return [claim.split("/")[1] for claim in claims]


def snapshot_cap_problems(text: str) -> list[str]:
    capped = capped_claims()
    # By name, not count: jellyfin's is the one capped claim.
    assert capped == ["jellyfin-config"], capped
    problems = [
        f'{alert}: expr lacks `pvc="{claim}"`'
        for alert in ("LonghornSnapshotNearCap", "LonghornSnapshotCapUnmonitored")
        for claim in capped
        if f'pvc="{claim}"' not in rule_expr(alert, text)
    ]
    # The cap is 2 x the PVC size, the smallest Longhorn accepts.
    size = re.fullmatch(r"(\d+)Gi", role_default("jellyfin", "jellyfin_k8s_size"))
    assert size, "jellyfin_k8s_size is no longer a plain Gi value"
    cap = int(size.group(1)) * 2 * GIB
    if f">= {cap} *" not in rule_expr("LonghornSnapshotNearCap", text):
        problems.append(f"LonghornSnapshotNearCap: expr lacks `>= {cap} *`")
    return problems


def test_every_capped_volume_is_watched_by_the_snapshot_rules():
    assert snapshot_cap_problems(RULES.read_text()) == []


def disk_floor_problems(text: str) -> list[str]:
    """`LonghornDiskOverSchedulingFloor` must page at k3s-host-checks' `k3s_disk_max_pct`.

    Both encode Longhorn's replica scheduling floor (100 minus its 25%
    storage-minimal-available-percentage): disk-health.sh pages daniel-box's root at it, and
    the rule pages each node's Longhorn disk at it. One moved alone would page the two
    nodes at different lines.
    """
    match = re.search(
        r"^k3s_disk_max_pct:\s*(\d+)\s*$", K3S_HOST_CHECKS_DEFAULTS.read_text(), re.M
    )
    assert match, "k3s-host-checks no longer declares k3s_disk_max_pct as a plain value"
    floor = int(match.group(1)) / 100
    expr = rule_expr("LonghornDiskOverSchedulingFloor", text)
    threshold = re.fullmatch(r".*\) > (\d+(?:\.\d+)?)", expr)
    assert threshold, (
        f"LonghornDiskOverSchedulingFloor no longer ends `) > <number>`: {expr}"
    )
    if float(threshold.group(1)) != floor:
        return [
            f"LonghornDiskOverSchedulingFloor: pages above {threshold.group(1)}, not {floor}"
        ]
    return []


def test_the_longhorn_disk_floor_is_the_host_checks_floor():
    assert disk_floor_problems(RULES.read_text()) == []


@pytest.mark.parametrize(
    ("check", "old", "new", "problems"),
    [
        pytest.param(
            allow_list_problems,
            '"healthy|unknown"',
            '"healthy"',
            [f'LonghornVolumeDegraded: expr lacks `state!~"{safe_robustness()}"`'],
            id="a-state-dropped-from-the-allow-list",
        ),
        pytest.param(
            valheim_floor_problems,
            "< 3221225472",
            "< 2147483648",
            ["PVCBelowFreeFloor: expr lacks `< 3221225472`"],
            id="a-floor-below-valheims-transient",
        ),
        pytest.param(
            snapshot_cap_problems,
            'pvc="jellyfin-config"',
            'pvc="other-config"',
            [
                'LonghornSnapshotNearCap: expr lacks `pvc="jellyfin-config"`',
                'LonghornSnapshotCapUnmonitored: expr lacks `pvc="jellyfin-config"`',
            ],
            id="a-snapshot-rule-watching-another-claim",
        ),
        pytest.param(
            snapshot_cap_problems,
            ">= 17179869184 *",
            ">= 8589934592 *",
            ["LonghornSnapshotNearCap: expr lacks `>= 17179869184 *`"],
            id="a-cap-that-is-not-twice-the-claim",
        ),
        # 0.755 keeps `> 0.75` as a substring, so only a numeric comparison catches it.
        pytest.param(
            disk_floor_problems,
            "longhorn_disk_capacity_bytes) > 0.75",
            "longhorn_disk_capacity_bytes) > 0.755",
            ["LonghornDiskOverSchedulingFloor: pages above 0.755, not 0.75"],
            id="a-disk-floor-off-the-host-checks-floor",
        ),
    ],
)
def test_a_drifted_storage_literal_is_flagged(check, old, new, problems):
    assert check(RULES.read_text().replace(old, new)) == problems
