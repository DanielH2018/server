"""The two Longhorn log rules fire on longhorn-manager's lines and name the volume or the pod.

LogQL has no `promtool test rules`, so each rule's own line filter and `regexp` stage run here
over line shapes. DISAGREE_REAL and HEALTHY_LINES are copied from the snapshot check of
2026-12-22. That check logged no `Detected corrupted replica`, and Loki holds no detach line, so
those come from the format strings of longhorn-manager v1.13.1
(`controller/monitor/snapshot_monitor.go`, `controller/kubernetes_pod_controller.go`).

Run: uv run pytest tests/services/alert_rules/test_longhorn_log_rules.py
"""

import re

import pytest

from _helpers import K8S_ROLES
from lib import yaml_fast
from lib.json_types import as_object

LOG_RULES = K8S_ROLES / "loki-homelab" / "files" / "rules" / "homelab-logs.yaml"
DISAGREE = "LonghornReplicasDisagree"
DETACH = "LonghornVolumeDetachedWhileUnmounting"
STAGES = re.compile(r"\|~ `([^`]+)` \| regexp `([^`]+)` \[\d+h\]\)\) > 0$")

VOLUME = "pvc-f7c223ec-c5fc-49d4-a0ab-c33f934dffbb"
EVENT = (
    r'time="2026-12-22T00:00:13.19061963Z" level=info msg="Event(v1.ObjectReference{'
    r"Kind:\"Engine\", Namespace:\"longhorn-system\", "
    r"Name:\"pvc-f7c223ec-c5fc-49d4-a0ab-c33f934dffbb-e-0\", "
    r"UID:\"30656eb7-8498-4246-9af8-9ea9fdf1097c\", APIVersion:\"longhorn.io/v1beta2\", "
    r"ResourceVersion:\"78661512\", FieldPath:\"\"}): type: 'Warning' "
)
EVENT_END = (
    '" func="record.(*eventBroadcasterImpl).StartLogging.func1" file="event.go:377"'
)
DISAGREE_REAL = (
    EVENT + "reason: 'FailedSnapshotDataIntegrityCheck' Failed to check the data "
    "integrity of snapshot autodeploy-prowlarr-32ba88ab-config-20261211122753 for volume "
    "pvc-f7c223ec-c5fc-49d4-a0ab-c33f934dffbb" + EVENT_END
)
CORRUPTED = (
    EVENT
    + "reason: 'Faulted' Detected corrupted replica tcp://10.42.1.32:10000"
    + EVENT_END
)
HEALTHY_LINES = (
    '[longhorn-instance-manager] time="2026-12-22T00:12:13.897057356Z" level=info '
    'msg="Hashing snapshot weekly-b-31ae4ef9-db93-4785-832e-677d964ec9b0 with rehash true" '
    'func="proxy.(*Proxy).SnapshotHash" file="snapshot.go:699" dataEngine=DATA_ENGINE_V1 '
    "engineName=pvc-c5ab84b1-9dbd-4209-9c70-5f6a6f028efb-e-0",
    "[pvc-c5ab84b1-9dbd-4209-9c70-5f6a6f028efb-r-721bb08a] "
    'time="2026-12-22T00:12:15.424219862Z" level=info msg="Snapshot '
    'weekly-b-31ae4ef9-db93-4785-832e-677d964ec9b0 checksum 05fded473d2b5540" '
    'func="replica.(*SnapshotHashJob).Execute.func1" file="hash.go:123"',
    'time="2026-12-22T00:13:25.132943692Z" level=info msg="Request (user: '
    "system:serviceaccount:flux-system:kustomize-controller, longhorn.io/v1beta2, "
    "Kind=Setting, namespace: longhorn-system, name: snapshot-data-integrity, "
    'operation: UPDATE)" func="admission.(*Handler).admit" file="admission.go:115"',
)

OLD_POD = "prowlarr-5d8f7c9b4-x2x7q"


def _pod_controller(message: str) -> str:
    return (
        'time="2026-12-24T21:40:18Z" level=info '
        f'msg="longhorn-kubernetes-pod-controller: {message}" '
        "controller=longhorn-kubernetes-pod node=daniel-box"
    )


DETACHED = _pod_controller(
    rf"deleted volume attachment \"csi-ddc9841d\" for force-deleted pod \"{OLD_POD}\""
)
# The cleanup's lines that do not prove a delete, and the delete made for a node that is down.
NOT_DETACHED = (
    _pod_controller(
        rf"found conflicting pod \"prowlarr-5d8f7c9b4-aaaaa\" with attachment for volume "
        rf"\"{VOLUME}\"; cleaning up volume attachment \"csi-ddc9841d\" for force-deleted "
        rf"pod \"{OLD_POD}\""
    ),
    _pod_controller(
        rf"deleting volume attachment \"csi-ddc9841d\" for force-deleted pod \"{OLD_POD}\""
    ),
    _pod_controller(
        rf"failed to delete volume attachment \"csi-ddc9841d\" for force-deleted pod "
        rf"\"{OLD_POD}\""
    ),
    _pod_controller(
        f"deleted volume attachment csi-ddc9841d for pod {OLD_POD} on downed node daniel-box"
    ),
)


def _rule(alert: str) -> dict:
    doc: dict = as_object(yaml_fast.safe_load(LOG_RULES.read_text()), "rules")
    [group] = doc["groups"]
    [rule] = [r for r in group["rules"] if r["alert"] == alert]
    return rule


def _captured(rule: dict, lines: tuple[str, ...]) -> list[dict[str, str]]:
    """The labels the rule captures from each line its filter keeps."""
    stages = STAGES.search(rule["expr"])
    assert stages, f"{rule['alert']}: expr has no line filter, regexp stage and range"
    line_filter, capture = stages.groups()
    found = []
    for line in lines:
        if re.search(line_filter, line):
            named = re.search(capture, line)
            found.append(named.groupdict() if named else {})
    return found


@pytest.mark.parametrize(
    ("alert", "line", "label", "value"),
    [
        (DISAGREE, DISAGREE_REAL, "volume", VOLUME),
        (DISAGREE, CORRUPTED, "volume", VOLUME),
        (DETACH, DETACHED, "deleted_pod", OLD_POD),
    ],
    ids=["integrity-check-failed", "corrupted-replica", "detached"],
)
def test_a_longhorn_fault_line_fires_and_names_its_subject(alert, line, label, value):
    rule = _rule(alert)
    assert _captured(rule, (line,)) == [{label: value}]
    assert rule["expr"].startswith(f"sum by ({label}) ")
    assert f"{{{{ $labels.{label} }}}}" in rule["annotations"]["summary"]


@pytest.mark.parametrize(
    ("alert", "lines"),
    [(DISAGREE, HEALTHY_LINES), (DETACH, HEALTHY_LINES + NOT_DETACHED)],
)
def test_a_healthy_run_is_quiet(alert, lines):
    assert _captured(_rule(alert), lines) == []


@pytest.mark.parametrize("alert", [DISAGREE, DETACH])
def test_every_alert_of_one_message_shares_its_description(alert):
    # homelab.tmpl prints a shared description once, and one that differs once per volume.
    assert "{{" not in _rule(alert)["annotations"]["description"]
