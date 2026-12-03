"""`MIRROR_DOWN`, the age case's reading of a snapshot mirror failure, over apt's output shapes.

apt reports a failed fetch on a `Failed to fetch <url>  <status>` line, or as detail lines under
an `Err:N <url> <suite> <component> <arch> <index>` line, or both with different statuses. The
property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/validate/tests/host_cases/test_bootstrap_age_case_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

from validate.validate_lib.bootstrap_age_case import MIRROR_DOWN

SNAPSHOT_HOSTS = st.sampled_from(
    ("https://snapshot.ubuntu.com", "http://snapshot.ubuntu.com")
)
OTHER_HOSTS = st.sampled_from(
    ("http://127.0.0.1:9", "https://archive.ubuntu.com", "http://ports.ubuntu.com")
)
paths = st.lists(
    st.text("abcdefghijklmnopqrstuvwxyz0123456789TZ-_.", min_size=1, max_size=12),
    min_size=1,
    max_size=5,
).map("/".join)
server_errors = st.integers(500, 599).map(lambda code: f"{code}  Server Error")
no_answers = st.sampled_from(
    (
        "Could not connect to snapshot.ubuntu.com:443 (185.125.189.36)",
        "Could not resolve 'snapshot.ubuntu.com'",
        "Temporary failure resolving 'snapshot.ubuntu.com'",
    )
)
mirror_down = server_errors | no_answers
not_down = st.sampled_from((200, 301, 304, 400, 403, 404, 410, 499)).map(
    lambda code: f"{code}  Not Found"
)
any_detail = mirror_down | not_down | st.just("Connection failed")
# At least one 5xx or no-answer line, anywhere among the IPs apt tried.
details_with_a_down_line = st.tuples(
    st.lists(any_detail, max_size=2), mirror_down, st.lists(any_detail, max_size=2)
).map(lambda parts: [*parts[0], parts[1], *parts[2]])


def err_block(index: int, url: str, details: list[str]) -> str:
    """apt's `Err:` line for `url`, with one indented line per detail."""
    lines = [f"Err:{index} {url} resolute/universe amd64 Packages"]
    lines += [f"  {detail} [IP: 185.125.189.36 443]" for detail in details]
    return "\n".join(lines) + "\n"


def failed_line(url: str, status: str) -> str:
    """apt's closing `Failed to fetch` line for `url`."""
    return f"E: Failed to fetch {url}/Packages  {status} [IP: 185.125.189.36 443]\n"


@given(
    SNAPSHOT_HOSTS,
    paths,
    st.integers(1, 99),
    details_with_a_down_line,
    not_down,
)
def test_a_5xx_under_a_snapshot_err_line_reads_as_down_whatever_the_closing_status(
    host, path, index, details, closing
):
    url = f"{host}/{path}"
    output = err_block(index, url, details) + failed_line(url, closing)

    assert MIRROR_DOWN.search(output)


@given(SNAPSHOT_HOSTS, paths, mirror_down)
def test_a_5xx_on_a_snapshot_failed_to_fetch_line_reads_as_down(host, path, status):
    assert MIRROR_DOWN.search(failed_line(f"{host}/{path}", status))


@given(
    SNAPSHOT_HOSTS,
    paths,
    st.integers(1, 99),
    st.lists(not_down | st.just("Connection failed"), min_size=1, max_size=3),
    not_down,
    OTHER_HOSTS,
    st.lists(mirror_down, min_size=1, max_size=2),
)
def test_a_snapshot_failure_with_no_5xx_does_not_read_as_down(
    host, path, index, details, closing, other_host, other_details
):
    url = f"{host}/{path}"
    output = (
        err_block(index, url, details)
        + err_block(index + 1, f"{other_host}/{path}", other_details)
        + failed_line(url, closing)
    )

    assert not MIRROR_DOWN.search(output)


@given(OTHER_HOSTS, paths, st.integers(1, 99), st.lists(mirror_down, min_size=1))
def test_a_5xx_from_another_source_does_not_read_as_down(host, path, index, details):
    url = f"{host}/{path}"
    output = err_block(index, url, details) + failed_line(url, details[0])

    assert not MIRROR_DOWN.search(output)
