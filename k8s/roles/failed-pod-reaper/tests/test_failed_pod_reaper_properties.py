"""`is_tombstone` over generated pods: every phase, reason, condition list and owner list.

The seed and the example count come from `tests/hypothesis_profiles.py`.
"""

from hypothesis import given
from hypothesis import strategies as st

import failed_pod_reaper

PHASES = st.sampled_from(["Pending", "Running", "Succeeded", "Failed", "Unknown"])
REASONS = st.one_of(
    st.none(),
    st.sampled_from(
        [
            "Terminated",
            "NodeShutdown",
            "UnexpectedAdmissionError",
            "OutOfcpu",
            "Evicted",
            "Preempting",
        ]
    ),
    st.text(max_size=20),
)
OWNER_KINDS = st.sampled_from(
    ["ReplicaSet", "Job", "DaemonSet", "StatefulSet", "InstanceManager"]
)
CONDITIONS = st.lists(
    st.fixed_dictionaries(
        {
            "type": st.sampled_from(
                ["DisruptionTarget", "Ready", "PodScheduled", "Initialized"]
            ),
            "status": st.sampled_from(["True", "False"]),
            "reason": st.sampled_from(
                ["TerminationByKubelet", "PodCompleted", "EvictionByEvictionAPI"]
            ),
        }
    ),
    max_size=4,
)
SHUTDOWN = {
    "type": "DisruptionTarget",
    "status": "True",
    "reason": "TerminationByKubelet",
}


def _pod(phase, reason, conditions, owner_kinds):
    owners = [{"kind": kind, "name": f"owner-{kind}"} for kind in owner_kinds]
    return {
        "metadata": {"name": "p", "uid": "u", "ownerReferences": owners},
        "status": {"phase": phase, "reason": reason, "conditions": conditions},
    }


@given(
    reason=REASONS.filter(lambda r: r != "Evicted"),
    conditions=CONDITIONS,
    other_owners=st.lists(OWNER_KINDS, max_size=2),
    position=st.integers(min_value=0, max_value=4),
)
def test_a_replicaset_pod_the_shutdown_stopped_cleanly_is_a_tombstone(
    reason, conditions, other_owners, position
):
    conditions = [*conditions[:position], SHUTDOWN, *conditions[position:]]
    pod = _pod("Succeeded", reason, conditions, ["ReplicaSet", *other_owners])
    assert failed_pod_reaper.is_tombstone(pod)


@given(
    phase=PHASES,
    conditions=CONDITIONS,
    owner_kinds=st.lists(OWNER_KINDS, max_size=3),
)
def test_an_evicted_pod_is_never_a_tombstone(phase, conditions, owner_kinds):
    pod = _pod(phase, "Evicted", [*conditions, SHUTDOWN], ["ReplicaSet", *owner_kinds])
    assert not failed_pod_reaper.is_tombstone(pod)


@given(
    reason=REASONS.filter(lambda r: r != "Evicted"),
    conditions=CONDITIONS.filter(
        lambda cs: (
            not any(
                c["type"] == "DisruptionTarget"
                and c["reason"] == "TerminationByKubelet"
                for c in cs
            )
        )
    ),
)
def test_a_succeeded_pod_without_the_shutdown_condition_is_kept(reason, conditions):
    pod = _pod("Succeeded", reason, conditions, ["ReplicaSet"])
    assert not failed_pod_reaper.is_tombstone(pod)
