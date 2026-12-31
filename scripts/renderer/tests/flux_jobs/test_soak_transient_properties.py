"""Which failed reads the soak retries, raw or wrapped.

They are a 429, a 5xx and every network error but a name that does not resolve.

`urlopen` wraps an error raised while connecting in a `URLError` and raises one from reading
the response bare, so each error is drawn both ways. The property tests run under the profile
`tests/hypothesis_profiles.py` loads.
"""

import errno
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
        ssl.SSLEOFError(ssl.SSL_ERROR_EOF, "EOF occurred in violation of protocol"),
        ssl.SSLError(ssl.SSL_ERROR_SSL, "tlsv1 alert internal error"),
        OSError(errno.EHOSTUNREACH, "No route to host"),
    ]
)


def _either_way(errors: st.SearchStrategy[OSError]) -> st.SearchStrategy[OSError]:
    return st.one_of(errors, errors.map(urllib.error.URLError))


@given(_either_way(_NOT_READY))
def test_a_network_error_is_retried(err):
    assert transient(err)


@given(
    _either_way(st.just(socket.gaierror(socket.EAI_NONAME, "Name does not resolve")))
)
def test_a_name_that_does_not_resolve_is_final(err):
    assert not transient(err)


@given(st.integers(min_value=400, max_value=599))
@example(429)
def test_an_http_status_is_retried_only_at_429_or_from_500(code):
    with urllib.error.HTTPError(
        "https://api", code, "status", Message(), BytesIO()
    ) as err:
        assert transient(err) is (code == 429 or code >= 500)
