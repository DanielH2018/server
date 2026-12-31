"""`gh_read` retries a read GitHub never answered, whatever gh prints around the fault.

The seed and the example count come from `tests/hypothesis_profiles.py`.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_gh_read_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

from deploy_tools.land_lib import gh_read

# What Go's network stack and gh print for a request that got no answer.
UNANSWERED = st.sampled_from(
    [
        "read: connection reset by peer",
        "connect: connection refused",
        "EOF",
        "unexpected EOF",
        "error connecting to api.github.com",
        "i/o timeout",
        "operation timed out",
        "HTTP 502: Bad Gateway",
        "dial tcp 140.82.112.6:443: connect: no route to host",
        "dial tcp: lookup api.github.com: no such host",
        "unexpected end of JSON input",
    ]
)
URLS = st.builds(
    "https://api.github.com/repos/o/r/pulls/{}/files".format, st.integers(1, 99999)
)


@given(st.sampled_from(["Get", "Post"]), URLS, UNANSWERED, st.sampled_from(["", "\n"]))
def test_a_request_that_got_no_answer_is_passing(method, url, fault, end):
    why = f'{method} "{url}": {fault}{end}'
    assert gh_read.is_transient(why)
    assert gh_read.GhReadFailed(why, 3).passing


@given(
    st.integers(400, 499),
    st.sampled_from(["Not Found", "Bad credentials", "Validation Failed", "Gone"]),
    URLS,
)
def test_a_4xx_answer_is_final(status, reason, url):
    why = f"gh: {reason} (HTTP {status}) ({url})"
    assert not gh_read.is_transient(why)
    assert not gh_read.GhReadFailed(why, 1).passing
