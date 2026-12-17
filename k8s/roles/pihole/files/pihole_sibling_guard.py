"""pihole's sibling guard: hold instance 1's Flux roll while pihole-2 has no ready DNS endpoint.

The Flux form of `roll_one.yml`'s sibling check, in `k8s/roles/pihole/builder.py:precheck` (target slice D5,
issue #5695). Under Flux the `pihole` Kustomization
rolls instance 1 whatever state instance 2 is in, and `pihole` cannot wait on `pihole-deferred`
without a cycle. This Job sits in front of `pihole` instead: while it fails, Flux holds `pihole`,
so instance 1 keeps serving at its old revision rather than rolling into a LAN-wide outage.

It reads two EndpointSlice lists, one per web Service, because each of those Services selects
exactly one instance; `pihole-dns` selects both, so instance 1 would satisfy it. An endpoint
counts as serving when its `ready` condition is not false and it is not `terminating`, so a
sibling inside its grace period counts as gone, as `roll_one.yml`'s `deletionTimestamp` check
does.

- No EndpointSlice for `pihole` passes at once. That is a first apply, or a rebuild, where the
  Service does not exist yet; the EndpointSlice controller keeps an empty placeholder slice for
  a Service with no endpoints, so an existing Service always has one. Refusing would deadlock:
  pihole-2 exists only after `pihole-deferred`, which waits on `pihole`, which would wait on
  this Job. It is the Flux form of `roll_one.yml` skipping the instance its apply just created.
- Otherwise the Job polls pihole-2's slices until one serving endpoint appears, for
  `GUARD_WAIT_SECONDS`, as `roll_one.yml` waits 300s for its sibling. It then fails.

It talks to the API server with the pod's ServiceAccount token, through `flux_job_connect`, and
the API server's CA reaches `urlopen` through `SSL_CERT_FILE`, which the Job sets. A read that
gets no answer, a 429 or a 5xx is retried inside the same wait, because `backoffLimit: 0` and
an unchanged Job name would turn one API blip into a hold that lasts until the next revision.
Retrying a read cannot pass the check on its own: only a ready pihole-2 endpoint passes it.
Any other error answer, such as a 403 from a missing grant, fails the Job at once.
`PIHOLE_INSTANCE_1_ROLL_DIGEST8` is in the spec only to rename the Job, and the script prints it.
Exit 0 when instance 1 may roll, 1 when it may not or a call fails, naming why.

Run: python3 pihole_sibling_guard.py (in the Job; it takes no arguments)
     uv run pytest k8s/roles/pihole/tests/test_pihole_sibling_guard.py
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
from collections.abc import Callable, Mapping
from pathlib import Path

from flux_job_connect import Request, open_url
from flux_job_parse import EndpointState, endpoint_states

API = "https://kubernetes.default.svc"
TOKEN_FILE = "/var/run/secrets/kubernetes.io/serviceaccount/token"
# The label the EndpointSlice controller puts on every slice it builds for a Service.
SERVICE_LABEL = "kubernetes.io/service-name"
# The seconds each API call may take.
CALL_TIMEOUT = 10
# The pause between two reads of the sibling's slices, in seconds.
POLL_SECONDS = 5
# The statuses a read retries: 0 is a read that got no answer at all (`Kube.get`).
RETRIED = frozenset({0, 429})


class Failed(Exception):
    """A call failed; the message names the object and the answer."""


class Transient(Failed):
    """A read got no answer, a 429 or a 5xx, so a later read may succeed."""


class Kube:
    """The API server, as one JSON GET per call.

    Attributes:
        base: The API server's URL.
        token: The ServiceAccount token sent as a bearer credential.
        opener: Opens a `Request`; `open_url` unless a test passes its own.
    """

    def __init__(self, base: str, token: str, opener: Callable = open_url):
        self.base = base
        self.token = token
        self.opener = opener

    def get(self, path: str) -> tuple[int, dict]:
        """GET `path`; the HTTP status and the parsed body, an error status included.

        A connection that fails, a read that times out or a TLS error returns status 0, with
        the error as the body's `message`, so the caller decides whether to retry.
        """
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/json",
        }
        request = Request(self.base + path, headers=headers, method="GET")
        try:
            with self.opener(request, timeout=CALL_TIMEOUT) as response:
                return response.status, _parse(response.read())
        except urllib.error.HTTPError as err:
            with err:
                return err.code, _parse(err.read())
        except OSError as err:
            return 0, {"message": repr(err)}


def _parse(raw: bytes) -> dict:
    try:
        value = json.loads(raw or b"{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def slices_path(namespace: str, service: str) -> str:
    """The list path of `service`'s EndpointSlices in `namespace`."""
    selector = urllib.parse.quote(f"{SERVICE_LABEL}={service}")
    return (
        f"/apis/discovery.k8s.io/v1/namespaces/{namespace}/endpointslices"
        f"?labelSelector={selector}"
    )


def slices(kube: Kube, namespace: str, service: str) -> list[dict]:
    """`service`'s EndpointSlices in `namespace`.

    Raises:
        Transient: The list got no answer, a 429 or a 5xx.
        Failed: The list answered with any other error status.
    """
    status, body = kube.get(slices_path(namespace, service))
    if status == 200:
        return body.get("items") or []
    answer = f"answered HTTP {status}" if status else "got no answer"
    message = f"listing {service}'s EndpointSlices {answer}: {body.get('message', '')}"
    if status in RETRIED or status >= 500:
        raise Transient(message)
    raise Failed(message)


def serving(items: list[dict]) -> int:
    """How many endpoints in the slices `items` are ready and not terminating.

    This follows the API, which reads a missing `ready` as true: an endpoint whose pod states
    no readiness still takes DNS traffic, so it keeps instance 1's roll unblocked.
    """
    return sum(
        state in (EndpointState.READY, EndpointState.UNSTATED)
        for state in endpoint_states(items)
    )


def run(
    kube: Kube,
    env: Mapping[str, str],
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> list[str]:
    """Decide whether instance 1 may roll, and return one report line each.

    Raises:
        Failed: A list answered with an error that is not retried, a read failed for the
            whole wait, or the sibling served nothing for the whole wait.
    """
    namespace = env["GUARD_NAMESPACE"]
    instance, sibling = env["GUARD_INSTANCE_SERVICE"], env["GUARD_SIBLING_SERVICE"]
    wait = env["GUARD_WAIT_SECONDS"]
    deadline = clock() + float(wait)

    def read(service: str) -> list[dict]:
        while True:
            try:
                return slices(kube, namespace, service)
            except Transient as err:
                if clock() >= deadline:
                    raise Failed(f"{err}, for the whole {wait}s wait") from err
            sleep(POLL_SECONDS)

    lines = [
        "guarding instance 1's roll "
        f"{env.get('PIHOLE_INSTANCE_1_ROLL_DIGEST8', 'unknown')}"
    ]
    if not read(instance):
        return [
            *lines,
            f"{instance} has no EndpointSlice, so this is its first apply",
        ]
    while True:
        count = serving(read(sibling))
        if count:
            return [
                *lines,
                f"{sibling} has {count} ready endpoint(s), so {instance} may roll",
            ]
        if clock() >= deadline:
            raise Failed(
                f"{sibling} had no ready endpoint for {wait}s, "
                f"so rolling {instance} would leave the LAN with no resolver"
            )
        sleep(POLL_SECONDS)


def main(
    argv: list[str] | None = None,
    env: Mapping[str, str] | None = None,
    kube: Kube | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.parse_args(argv)
    if kube is None:
        kube = Kube(API, Path(TOKEN_FILE).read_text().strip())
    try:
        lines = run(kube, os.environ if env is None else env, sleep, clock)
    except Failed as err:
        print(f"pihole-sibling-guard: {err}", file=sys.stderr)
        return 1
    for line in lines:
        print(f"pihole-sibling-guard: {line}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
