"""The Bearer-token client of Karakeep's REST API that the role's scripts share.

Stdlib only. Every request goes through `flux_job_connect.open_url`, which each script's
ConfigMap ships beside it. It retries a refused connect for the client's budget and fails at once
on any answer, an HTTP error status included.
"""

import json
import urllib.parse
from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Protocol

from flux_job_connect import Request, open_url


class _Response(Protocol):
    def read(self) -> bytes: ...


Opener = Callable[..., AbstractContextManager[_Response]]


class Api:
    """A thin Bearer-token client. `opener` is the transport, so a test can record calls.

    Each request retries a refused connect for `connect_budget_seconds`.
    """

    def __init__(
        self,
        base_url: str,
        api_key: str,
        connect_budget_seconds: float,
        opener: Opener = open_url,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.connect_budget_seconds = connect_budget_seconds
        self.opener = opener

    def request(
        self,
        method: str,
        path: str,
        params: dict | None = None,
        body: dict | None = None,
    ) -> dict:
        """Send one request, `body` as JSON, and return the JSON answer ({} when empty).

        The socket waits 60 seconds, for a page of bookmarks with their content.
        """
        url = f"{self.base_url}/{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        headers = {"Authorization": f"Bearer {self.api_key}"}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode()
        req = Request(url, data=data, method=method, headers=headers)
        with self.opener(
            req, timeout=60, retry_seconds=self.connect_budget_seconds
        ) as resp:
            answer = resp.read()
        return json.loads(answer) if answer else {}
