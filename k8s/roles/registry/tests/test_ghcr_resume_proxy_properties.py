"""Properties of the ghcr-mirror sidecar's `forwarded` over any order of repeated header lines.

Run: uv run pytest k8s/roles/registry/tests/test_ghcr_resume_proxy_properties.py
"""

from email.message import Message

from hypothesis import given
from hypothesis import strategies as st

import ghcr_resume_proxy

MANIFEST_TYPES = (
    "application/vnd.docker.distribution.manifest.v2+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.oci.image.index.v1+json",
)


@given(
    accepts=st.permutations(MANIFEST_TYPES).flatmap(
        lambda types: st.integers(1, len(types)).map(lambda n: types[:n])
    ),
    agent=st.sampled_from(["", "distribution/v3.1.2"]),
    token=st.sampled_from(["", "Bearer djE6cmF5ZGFr"]),
)
def test_every_accept_line_reaches_upstream_in_its_order(accepts, agent, token):
    headers = Message()
    for accept in accepts:
        headers["Accept"] = accept
    if agent:
        headers["User-Agent"] = agent
    if token:
        headers["Authorization"] = token

    sent = ghcr_resume_proxy.forwarded(headers)

    assert sent["Accept"].split(", ") == list(accepts)
    assert sent.get("User-Agent") == (agent or None)
    assert sent.get("Authorization") == (token or None)
