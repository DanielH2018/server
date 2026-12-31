"""The soak Job's reads: the API server, source-controller's artifacts and Prometheus.

`flux_soak.py` judges R through a `Reads`, which a test replaces with fixtures, and the Job
builds the live one with `live_reads`. Every connection goes through
`flux_job_connect.open_url`, and the API server's CA reaches `urlopen` through `SSL_CERT_FILE`,
which the Job sets. A read raises `TransientError` for a 429, a 5xx, a cut-off answer or a
network error, which `flux_soak` retries until a deadline, and `SoakError` for another HTTP
status or a name that does not resolve.

Run: imported only, by `flux_soak.py`, which the soak Job's ConfigMap carries it beside.
"""

import json
import time
import urllib.error
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode

from flux_job_connect import Request, open_url
from flux_job_parse import parse_prom_result

API = "https://kubernetes.default.svc"
TOKEN_FILE = "/var/run/secrets/kubernetes.io/serviceaccount/token"
# `socket.EAI_AGAIN` on Linux, a resolver's "Try again". The Job census refuses that import.
EAI_AGAIN = -3


class SoakError(Exception):
    """The soak cannot reach a verdict, or a read it must not narrow on failed."""


class SupersededError(SoakError):
    """`homelab` moved off R, so another promotion's soak or an operator owns the verdict."""


class TransientError(SoakError):
    """A read failed or found state a later read may move past, such as a 5xx or a timeout."""


def transient(err: OSError) -> bool:
    """Whether `err` is a 429, a 5xx or a network error other than a name that does not resolve.

    A k3s upgrade restarts the API server and CoreDNS under the soak. The API server then
    answers 503 or 429 or drops the connection for a few seconds, and a name lookup fails
    until CoreDNS is back. A loaded API server times a read out, and a busy node cuts a TLS
    handshake off or has no route for a moment. A server that stays unreadable still fails the
    soak at its deadline. Any other 4xx is a real refusal and stays fatal, as does a name that
    does not resolve.
    """
    if isinstance(err, urllib.error.HTTPError):
        return err.code == 429 or err.code >= 500
    reason = err.reason if isinstance(err, urllib.error.URLError) else err
    if not isinstance(reason, OSError):
        return False
    # The resolver's errors are the ones with a negative number.
    return reason.errno is None or reason.errno >= 0 or reason.errno == EAI_AGAIN


def parse_time(text: str) -> float:
    return datetime.fromisoformat(text).timestamp()


@dataclass
class Reads:
    """Every read the soak makes, one callable each, so a test replaces them with fixtures.

    Attributes:
        api: the parsed JSON at an API server path. Raises SoakError on any failure.
        fetch: the bytes at an artifact URL. Raises SoakError on any failure.
        query: a PromQL instant query's `data.result`, at a Unix time or now.
        prometheus_start: when the Prometheus process started, as a Unix time.
        clock: the Unix time now.
        sleep: waits; a test passes its own.
    """

    api: Callable[[str], dict]
    fetch: Callable[[str], bytes]
    query: Callable[[str, float | None], list]
    prometheus_start: Callable[[], float]
    clock: Callable[[], float] = time.time
    sleep: Callable[[float], None] = time.sleep


def live_reads(
    prometheus: str,
    token_file: str = TOKEN_FILE,
    sleep: Callable[[float], None] = time.sleep,
) -> Reads:
    """The reads the Job makes, each through `open_url`, which waits on `sleep` to retry."""
    token = Path(token_file).read_text().strip()

    def get(request: Request | str, what: str) -> bytes:
        try:
            with open_url(request, timeout=30, sleep=sleep) as response:
                return response.read()
        except urllib.error.HTTPError as err:
            err.close()
            error = TransientError if transient(err) else SoakError
            raise error(f"{what}: HTTP {err.code}") from err
        except OSError as err:
            error = TransientError if transient(err) else SoakError
            raise error(f"{what}: {err}") from err
        except Exception as err:
            # A body cut off before its Content-Length raises `http.client.IncompleteRead`,
            # which is no OSError. The Job census refuses the import that would name it.
            raise TransientError(f"{what}: {err!r}") from err

    def get_json(request: Request | str, what: str) -> dict:
        answer = get(request, what)
        try:
            return json.loads(answer)
        except ValueError as err:
            raise TransientError(
                f"{what}: the answer is not whole JSON: {err}"
            ) from err

    def api(path: str) -> dict:
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        return get_json(Request(API + path, headers=headers), path)

    def query(promql: str, at: float | None) -> list:
        params = {"query": promql} | ({} if at is None else {"time": f"{at:.3f}"})
        body = get_json(f"{prometheus}/api/v1/query?{urlencode(params)}", promql)
        try:
            return parse_prom_result(body)
        except ValueError as err:
            raise SoakError(f"{promql}: {err}") from err

    def prometheus_start() -> float:
        url = f"{prometheus}/api/v1/status/runtimeinfo"
        body = get_json(url, url)
        data = body.get("data") if isinstance(body, dict) else None
        start = data.get("startTime") if isinstance(data, dict) else None
        try:
            return parse_time(start if isinstance(start, str) else "")
        except ValueError as err:
            raise SoakError(f"{url}: no ISO data.startTime in {body!r:.80}") from err

    return Reads(api, lambda url: get(url, url), query, prometheus_start)
