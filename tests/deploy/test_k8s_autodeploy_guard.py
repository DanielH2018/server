"""An auto-deployable role accounts for the volumes it renders and mounts.

A bad image can migrate a volume before anyone looks, so the pre-apply Longhorn snapshot must
name the right claims, and a mounted claim no revert covers must be a known one. The guards on
probes and on batch workloads are test_k8s_autodeploy_rollout_gates.py and
test_k8s_autodeploy_batch_gates.py.
"""

import json

import pytest
from _autodeploy import (
    _K8S_ROLES,
    _auto_deployable,
    _role_defaults,
    _roles,
)
from _k8s_render import rendered_role_texts
from _role_census import role_dirs
from _autodeploy_claims import (
    _claim_name_refs,
    _migrating_state,
    _rendered_pvc_claims,
    _snapshot_pvcs,
)
from deploy_tools.promote_lib import stateful
from deploy_tools.promote_lib.verify_promotion import DIGESTS_FILE
from renderer.renderer_lib.bundle import CLUSTER_DIR
from renderer.renderer_lib.snapshot import (
    DATA_VERSION,
    SnapshotClaim,
    snapshot_files,
)

# The library every media role mounts from k8s/media-volume. A revert of one role's config volume
# leaves it as it is, and a library rescan makes the two agree again.
SHARED_NOT_REVERTED = {"media-data"}


def test_a_builder_role_is_read_for_its_strategy_and_mounts() -> None:
    """Non-vacuity: jellyfin renders through a builder, and both readers still see it."""
    jellyfin = _K8S_ROLES / "jellyfin"
    assert _migrating_state(jellyfin)
    assert {"jellyfin-config", "media-data"} <= _claim_name_refs(jellyfin)


def _restated_stances(text: str) -> list[str]:
    """The comment block directly above `k8s_autodeploy:`, unless it opens with `# DECIDED:`."""
    lines = text.splitlines()
    at = next((n for n, x in enumerate(lines) if x.startswith("k8s_autodeploy:")), 0)
    start = at
    while start and lines[start - 1].startswith("#"):
        start -= 1
    block = lines[start:at]
    return [] if not block or block[0].startswith("# DECIDED:") else block


def test_a_stance_restated_in_a_comment_is_flagged() -> None:
    stance = 'k8s_autodeploy: true\nk8s_autodeploy_reason: "stateless"\n'
    assert _restated_stances("# Stateless: no PVC.\n" + stance)
    assert not _restated_stances("# DECIDED: `true`. No state.\n# More.\n" + stance)


def test_each_stance_is_explained_once_in_its_reason() -> None:
    """`k8s_autodeploy_reason` holds why; a comment beside it is a copy that drifts."""
    offenders = {
        role.name: block
        for role in role_dirs()
        if (defaults := role / "defaults/main.yml").is_file()
        and (block := _restated_stances(defaults.read_text()))
    }
    assert not offenders, (
        f"move the comment above k8s_autodeploy into k8s_autodeploy_reason: {offenders}"
    )


def test_snapshot_pvc_declarations_match_rendered_claims() -> None:
    """A declared `k8s_autodeploy_snapshot_pvcs` entry must be a claim the role renders.

    A typo'd claim name snapshots nothing and says nothing at deploy time, so this is the only
    catch.
    """
    declared = {role.name: _snapshot_pvcs(role) for role in _roles()}
    assert declared["prowlarr"] == {"prowlarr-config"}
    assert declared["authelia"] == {"authelia-config"}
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


def test_a_snapshot_role_names_every_version_that_shapes_its_data() -> None:
    """A version a snapshot role pins is in an image or in the `DATA_VERSION` annotation.

    `promote` compares those two to decide whether a failed revision may have migrated the data.
    A plugin pinned in a start script alone would read as a settings change, and be reset.
    """
    pins = {
        (role.name, key): str(value)
        for role in _roles()
        if _snapshot_pvcs(role)
        for key, value in _role_defaults(role).items()
        if key.endswith("_version")
    }
    assert ("jellyfin", "jellyfin_k8s_anisync_version") in pins
    named = {
        name: "\n".join(
            line
            for _, _, text in rendered_role_texts(name)
            for line in text.splitlines()
            if DATA_VERSION in line or line.lstrip(" -").startswith("image:")
        )
        for name, _ in pins
    }
    hidden = [
        key for (name, key), version in pins.items() if version not in named[name]
    ]
    assert not hidden, (
        f"pinned outside every image and the {DATA_VERSION} annotation: {hidden}"
    )


@pytest.mark.parametrize(
    ("setting", "held"),
    [("authelia_k8s_image", ["authelia"]), ("authelia_k8s_cookie_name", [])],
    ids=["version", "setting"],
)
def test_authelia_holds_without_a_reset_only_on_a_new_version(
    setting: str, held: list[str]
) -> None:
    role = _K8S_ROLES / "authelia"
    value = str(_role_defaults(role)[setting])

    def bundle(own: str, new: str) -> dict[str, bytes]:
        files = {
            f"{CLUSTER_DIR}/authelia/{name}": text.replace(value, new).encode()
            for _, name, text in rendered_role_texts("authelia")
        }
        claims = {c: SnapshotClaim("default", "app:1") for c in _snapshot_pvcs(role)}
        job = snapshot_files(
            "authelia", own * 8, claims, "img:1", 3, 600, 5, 540, {"s.py": ""}
        )
        files |= {
            f"{CLUSTER_DIR}/authelia-snapshot/{name}": text.encode()
            for name, text in job.items()
        }
        digests = {"authelia": {"own": own, "footprint": own}}
        return files | {DIGESTS_FILE: json.dumps(digests).encode()}

    before, after = bundle("a", value), bundle("b", "changed")
    assert any(
        before[name] != after[name] for name in before if "/authelia/" in name
    ), f"{setting} is not in the render"
    assert list(stateful.record(after, before, "")["stateful"]) == held


def test_auto_deployable_roles_account_for_every_claim_they_mount() -> None:
    """Every claim an auto-deployable role mounts is its own, snapshotted, or shared on purpose."""
    offenders = []
    for role in role_dirs():
        if not _auto_deployable(role):
            continue
        foreign = (
            _claim_name_refs(role)
            - _rendered_pvc_claims(role)
            - _snapshot_pvcs(role)
            - SHARED_NOT_REVERTED
        )
        if foreign:
            offenders.append(f"  {role.name}: mounts {sorted(foreign)}")

    assert not offenders, (
        "auto-deployable role(s) mount state that k8s/volume-revert will NOT roll back, with "
        "nobody having recorded that the trade-off was weighed. Either add the claim to "
        "k8s_autodeploy_snapshot_pvcs (if reverting it is safe) or set k8s_autodeploy to "
        "false:\n" + "\n".join(offenders)
    )
