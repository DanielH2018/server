"""The Kubernetes API client a Flux Job script calls the API server with.

A Job script carries this file and `flux_job_connect.py` beside it as byte-identical copies;
the Job census in `scripts/renderer/tests/_job_census.py` holds both. The API server's CA
reaches the connection through `SSL_CERT_FILE`, which the Job sets. Standard library only: the
Job image is `python:3.15-alpine`.

Typical usage example:

    from flux_job_kube import Kube

    status, body = Kube("https://kubernetes.default.svc", token).call("GET", "/api/v1/nodes")
"""

import json
import urllib.error
from collections.abc import Callable, Mapping

from flux_job_connect import Request, open_url

__all__ = ["Kube"]

# The seconds each API call may take. `open_url` retries a refused connect on top.
CALL_TIMEOUT = 10


class Kube:
    """The API server, as one JSON call per method.

    Attributes:
        base: The API server's URL.
        token: The ServiceAccount token sent as a bearer credential.
        opener: Opens a `Request`; `open_url` unless a test passes its own.
    """

    def __init__(self, base: str, token: str, opener: Callable = open_url) -> None:
        self.base = base
        self.token = token
        self.opener = opener

    def call(
        self, method: str, path: str, body: Mapping | None = None
    ) -> tuple[int, dict]:
        """`method` on `path`; the HTTP status and the parsed body, an error status included.

        A PATCH body goes as a JSON merge patch, because the API server answers a PATCH sent
        as plain `application/json` with 415. An answer that is no JSON object reads as `{}`.
        """
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/json",
        }
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = (
                "application/merge-patch+json"
                if method == "PATCH"
                else "application/json"
            )
        request = Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with self.opener(request, timeout=CALL_TIMEOUT) as response:
                return response.status, _parse(response.read())
        except urllib.error.HTTPError as err:
            with err:
                return err.code, _parse(err.read())


def _parse(raw: bytes) -> dict:
    try:
        value = json.loads(raw or b"{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}
