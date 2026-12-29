import io
import json
import urllib.error
from email.message import Message

import pytest

from flux_job_kube import Kube


class _Response(io.BytesIO):
    status = 200


@pytest.mark.parametrize(
    ("method", "content_type"),
    [("PATCH", "application/merge-patch+json"), ("POST", "application/json")],
)
def test_a_body_goes_as_the_content_type_its_method_takes(method, content_type):
    """The API server answers a PATCH sent as plain `application/json` with 415."""
    sent = []

    def record(request, *, timeout):
        sent.append(request)
        return _Response(b"{}")

    Kube("https://api", "token", opener=record).call(method, "/x", {"spec": {"a": 1}})
    (request,) = sent
    assert request.full_url == "https://api/x"
    assert request.get_method() == method
    assert request.get_header("Authorization") == "Bearer token"
    assert request.get_header("Content-type") == content_type
    assert json.loads(request.data) == {"spec": {"a": 1}}


def test_an_error_status_is_returned_as_an_answer():
    def refuse(request, *, timeout):
        raise urllib.error.HTTPError(
            request.full_url,
            403,
            "Forbidden",
            Message(),
            io.BytesIO(b'{"message":"no"}'),
        )

    kube = Kube("https://api", "token", opener=refuse)
    assert kube.call("GET", "/x") == (403, {"message": "no"})


@pytest.mark.parametrize("raw", [b"", b"upstream error", b"[1]"])
def test_an_answer_that_is_no_json_object_reads_as_empty(raw):
    kube = Kube("https://api", "token", opener=lambda request, timeout: _Response(raw))
    assert kube.call("GET", "/x") == (200, {})
