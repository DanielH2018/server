"""The PV and probe pod the drill creates carry the literals its admission policy requires.

No CEL evaluator runs here, so these tests read the policy's literals: the name prefix in every
`startsWith`, the CSI driver, the Volume's group label and the volume types its allowlist
names. They compare those literals with the objects a passing run of the rendered script hands
to `kubectl`. A policy
literal the script does not produce refuses every nightly drill under `Deny`.

Run: uv run pytest tests/longhorn/test_longhorn_restore_drill_admission.py
"""

import json
import re
from pathlib import Path

from _k8s_render import render_role_template
from _restore_drill import harness
from lib import yaml_fast


def _validations() -> list[str]:
    docs = yaml_fast.safe_load_all(
        render_role_template("longhorn-restore-drill", "admission-policy.yaml.j2")
    )
    (policy,) = [d for d in docs if d and d["kind"] == "ValidatingAdmissionPolicy"]
    return [v["expression"] for v in policy["spec"]["validations"]]


def _prefix(validations: list[str]) -> str:
    prefixes = {
        p for e in validations for p in re.findall(r"startsWith\('([^']+)'\)", e)
    }
    assert len(prefixes) == 1, prefixes
    return prefixes.pop()


def test_the_drill_pv_carries_the_prefix_and_driver_the_policy_requires(
    tmp_path: Path,
) -> None:
    # fact: k8s/roles/longhorn-restore-drill/CLAUDE.md#An admission policy narrows the drill's writes; no test evaluates its CEL
    validations = _validations()
    (driver,) = {
        d for e in validations for d in re.findall(r"csi\.driver == '([^']+)'", e)
    }
    run = harness(tmp_path, ["some-config"])
    proc = run(restore="pass")
    assert proc.returncode == 0, proc.stderr
    (pv,) = [
        d
        for d in yaml_fast.safe_load_all((run.fixtures / "applied.yaml").read_text())
        if d and d["kind"] == "PersistentVolume"
    ]
    assert pv["metadata"]["name"].startswith(_prefix(validations))
    assert pv["spec"]["csi"]["driver"] == driver
    assert pv["spec"]["csi"]["volumeHandle"] == pv["metadata"]["name"]


def test_the_probe_pod_mounts_only_allowlisted_volumes_and_no_token(
    tmp_path: Path,
) -> None:
    # fact: k8s/roles/longhorn-restore-drill/CLAUDE.md#An admission policy narrows the drill's writes; no test evaluates its CEL
    validations = _validations()
    (volume_rule,) = [e for e in validations if "object.spec.volumes.all" in e]
    allowed = set(re.findall(r"has\(v\.(\w+)\)", volume_rule))
    run = harness(tmp_path, ["some-config"])
    proc = run(restore="pass")
    assert proc.returncode == 0, proc.stderr
    (call,) = [c for c in run.calls if " run " in c]
    pod = json.loads(call.split("--overrides=", 1)[1])["spec"]
    assert pod["automountServiceAccountToken"] is False
    kinds = {k for v in pod["volumes"] for k in v if k != "name"}
    assert kinds and kinds <= allowed, (kinds, allowed)
    prefix = _prefix(validations)
    assert all(
        v["persistentVolumeClaim"]["claimName"].startswith(prefix)
        for v in pod["volumes"]
        if "persistentVolumeClaim" in v
    )


def test_the_drill_volume_and_claim_carry_the_label_and_binding_the_policy_requires(
    tmp_path: Path,
) -> None:
    # fact: k8s/roles/longhorn-restore-drill/CLAUDE.md#An admission policy narrows the drill's writes; no test evaluates its CEL
    validations = _validations()
    ((label, value),) = {
        m
        for e in validations
        for m in re.findall(r"object\.metadata\.labels\['([^']+)'\] == '([^']+)'", e)
    }
    (volume_rule,) = [e for e in validations if label in e]
    assert "!has(object.spec.dataSource)" in volume_rule
    (claim_rule,) = [e for e in validations if "object.spec.volumeName" in e]
    assert "object.spec.volumeName == object.metadata.name" in claim_rule
    assert {"dataSource", "dataSourceRef"} <= set(
        re.findall(r"!has\(object\.spec\.(\w+)\)", claim_rule)
    )
    run = harness(tmp_path, ["some-config"])
    proc = run(restore="pass")
    assert proc.returncode == 0, proc.stderr
    applied = {
        d["kind"]: d
        for d in yaml_fast.safe_load_all((run.fixtures / "applied.yaml").read_text())
        if d
    }
    volume, claim = applied["Volume"], applied["PersistentVolumeClaim"]
    assert volume["metadata"]["name"].startswith(_prefix(validations))
    assert volume["metadata"]["labels"][label] == value
    assert "dataSource" not in volume["spec"]
    assert claim["spec"]["volumeName"] == claim["metadata"]["name"]
    assert claim["metadata"]["name"].startswith(_prefix(validations))
    assert not {"dataSource", "dataSourceRef"} & claim["spec"].keys()
