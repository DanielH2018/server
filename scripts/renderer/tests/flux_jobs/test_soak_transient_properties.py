"""Which failed reads the soak retries, raw or wrapped.

They are a 429, a 5xx, a dropped connection, a timeout and a temporary DNS failure.

`urlopen` wraps an error raised while connecting in a `URLError` and raises one from reading
the response bare, so each error is drawn both ways. The property tests run under the profile
`tests/hypothesis_profiles.py` loads.
"""

import http.client
import socket
import ssl
import urllib.error
from email.message import Message
from io import BytesIO

from hypothesis import example, given
from hypothesis import strategies as st

from soak_reads import transient

_NOT_READY = st.sampled_from(
    [
        TimeoutError("The read operation timed out"),
        socket.timeout("timed out"),
        ConnectionRefusedError(111, "Connection refused"),
        ConnectionResetError(104, "Connection reset by peer"),
        ConnectionAbortedError(103, "Software caused connection abort"),
        BrokenPipeError(32, "Broken pipe"),
        http.client.RemoteDisconnected("Remote end closed connection"),
        socket.gaierror(socket.EAI_AGAIN, "Try again"),
    ]
)
_FATAL = st.sampled_from(
    [
        ssl.SSLCertVerificationError(1, "certificate verify failed"),
        PermissionError(13, "Permission denied"),
        FileNotFoundError(2, "No such file"),
        OSError(22, "Invalid argument"),
        socket.gaierror(socket.EAI_NONAME, "Name does not resolve"),
    ]
)


def _either_way(errors: st.SearchStrategy[OSError]) -> st.SearchStrategy[OSError]:
    return st.one_of(errors, errors.map(urllib.error.URLError))


@given(_either_way(_NOT_READY))
def test_a_timeout_dropped_connection_or_dns_try_again_is_retried(err):
    assert transient(err)


@given(_either_way(_FATAL))
def test_another_socket_failure_is_fatal(err):
    assert not transient(err)


@given(st.integers(min_value=400, max_value=599))
@example(429)
def test_an_http_status_is_retried_only_at_429_or_from_500(code):
    with urllib.error.HTTPError(
        "https://api", code, "status", Message(), BytesIO()
    ) as err:
        assert transient(err) is (code == 429 or code >= 500)
