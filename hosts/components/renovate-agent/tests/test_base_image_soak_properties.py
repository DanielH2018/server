"""A base-image digest bump is routine only for the digest Docker Hub has served long enough."""

from datetime import UTC, datetime, timedelta

import renovate_floor as floor
from hypothesis import example, given
from hypothesis import strategies as st

_NOW = datetime(2030, 1, 31, tzinfo=UTC)
_SOAK = timedelta(days=floor.BASE_IMAGE_SOAK_DAYS)
_digests = st.sampled_from(("a" * 64, "b" * 64))
_ages = st.timedeltas(min_value=-_SOAK, max_value=3 * _SOAK)


@given(age=_ages, served=_digests, added=_digests)
@example(age=_SOAK, served="a" * 64, added="a" * 64)
@example(age=_SOAK - timedelta(microseconds=1), served="a" * 64, added="a" * 64)
def test_the_exemption_needs_both_the_digest_and_its_age(age, served, added):
    line = "FROM python:3.15-slim@sha256:"
    patch = f"@@ -1 +1 @@\n-{line}{'c' * 64}\n+{line}{added}"
    path = "k8s/roles/homelab-mcp/templates/Dockerfile.j2"
    files = [{"status": "modified", "filename": path, "patch": patch}]
    push = floor.TagPush(f"sha256:{served}", _NOW - age)
    routine = floor.Routine(lambda _: ("", ""), _NOW, True, lambda _: push)
    assert (routine.problems(files, [path]) == []) == (served == added and age >= _SOAK)
