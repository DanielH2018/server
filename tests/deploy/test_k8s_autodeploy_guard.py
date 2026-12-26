"""An auto-deployable role accounts for the volumes it renders and mounts.

A bad image can migrate a volume before anyone looks, so the pre-apply Longhorn snapshot must
name the right claims, and a mounted claim no revert covers must be acknowledged. The guards on
probes and on batch workloads are test_k8s_autodeploy_rollout_gates.py and
test_k8s_autodeploy_batch_gates.py.
"""

from _autodeploy import (
    _K8S_ROLES,
    _auto_deployable,
    _role_defaults,
    _roles,
)
from _role_census import role_dirs
from _autodeploy_claims import (
    _claim_name_refs,
    _migrating_state,
    _rendered_pvc_claims,
    _snapshot_pvcs,
)


def test_a_builder_role_is_read_for_its_strategy_and_mounts() -> None:
    """Non-vacuity: jellyfin renders through a builder, and both readers still see it."""
    jellyfin = _K8S_ROLES / "jellyfin"
    assert _migrating_state(jellyfin)
    assert {"jellyfin-config", "media-data"} <= _claim_name_refs(jellyfin)


def test_snapshot_pvc_declarations_match_rendered_claims() -> None:
    """A declared `k8s_autodeploy_snapshot_pvcs` entry must be a claim the role renders.

    A typo'd claim name snapshots nothing and says nothing at deploy time, so this is the only
    catch.
    """
    declared = {role.name: _snapshot_pvcs(role) for role in _roles()}
    assert declared["prowlarr"] == {"prowlarr-config"}
    not_rendered = {
        name: sorted(missing)
        for name, claims in declared.items()
        if claims and (missing := claims - _rendered_pvc_claims(_K8S_ROLES / name))
    }
    assert not not_rendered, (
        f"declared claims their role does not render: {not_rendered}"
    )


def test_auto_deployable_migrating_state_roles_declare_snapshot_pvcs() -> None:
    """An auto-deployable role with the Recreate and claim shape declares a claim to snapshot."""
    candidates = [
        role for role in _roles() if _auto_deployable(role) and _migrating_state(role)
    ]
    assert "prowlarr" in {role.name for role in candidates}
    offenders = [role.name for role in candidates if not _snapshot_pvcs(role)]
    assert not offenders, (
        "auto-deployable role(s) with the Recreate and claim shape declare no "
        "k8s_autodeploy_snapshot_pvcs, so a bad image swap can migrate the volume with no "
        f"pre-apply recovery point: {offenders}"
    )


def test_auto_deployable_roles_account_for_every_claim_they_mount() -> None:
    """Every claim an auto-deployable role mounts is either revert-covered or explicitly acked."""
    offenders = []
    for role in role_dirs():
        if not _auto_deployable(role):
            continue
        acked = set(_role_defaults(role).get("k8s_autodeploy_unreverted_claims") or [])
        foreign = (
            _claim_name_refs(role)
            - _rendered_pvc_claims(role)
            - _snapshot_pvcs(role)
            - acked
        )
        if foreign:
            offenders.append(f"  {role.name}: mounts {sorted(foreign)}")

    assert not offenders, (
        "auto-deployable role(s) mount state that k8s/volume-revert will NOT roll back, with "
        "nobody having recorded that the trade-off was weighed. Either add the claim to "
        "k8s_autodeploy_snapshot_pvcs (if reverting it is safe) or list it in "
        "k8s_autodeploy_unreverted_claims with the reason in k8s_autodeploy_reason:\n"
        + "\n".join(offenders)
    )
