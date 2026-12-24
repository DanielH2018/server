"""`health_check_failed` reads a failure only from a health check that ran to an end.

The seed and the example count come from `tests/hypothesis_profiles.py`.

Run: uv run pytest scripts/deploy_tools/tests/promote/test_health_check_failed_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

from _land_wait_fakes import M, soak_at
from deploy_tools.kustomizations import health_check_failed

STATUSES = st.sampled_from(["True", "False", "Unknown"])
REASONS = st.sampled_from(["HealthCheckFailed", "Progressing", "ArtifactFailed"])
MESSAGES = st.text(max_size=80)


@given(STATUSES, REASONS, MESSAGES)
def test_a_cancelled_check_judges_nothing_whatever_precedes_the_cancellation(
    status, reason, before
):
    soak = soak_at(M, status, reason, f"{before}context canceled")
    assert not health_check_failed(soak)


@given(STATUSES, REASONS, MESSAGES)
def test_only_a_false_ready_from_the_health_check_is_a_failure(status, reason, message):
    soak = soak_at(M, status, reason, f"{message}: job failed")
    failed = (status, reason) == ("False", "HealthCheckFailed")
    assert health_check_failed(soak) is failed
