"""The host-side Prometheus and Loki client: endpoints, the curl read and the JSON parse.

`lib/obs_api.py` builds the query URLs; this module finds the stores and reads them. A
host shell's resolver bypasses the LAN DNS, so every cluster route is read through curl
with a `--resolve` pin to the MetalLB ingress VIP (`k8s_endpoint`).

A read that fails raises `Unreadable`, a `SystemExit` with `PROBE_UNREADABLE` (75), so a
probe that lets it propagate exits with probe's "could not read" code rather than 1.

`CLIENT` is the default `Client`. A caller that wants another transport builds its own
`Client(fetch=...)`.

Typical usage example:

    base, pin = prom_endpoint()
    data = CLIENT.parsed(prom_query_url(base, "up == 0"), resolve=pin)
"""

import json
import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass

from lib import estate
from lib.exit_codes import PROBE_UNREADABLE
from lib.json_types import JsonObject, JsonValue
from lib.repo_paths import REPO

DEFAULT_TIMEOUT = 10

VIA_PROXY_ENV = "HOMELAB_PROBE_VIA_PROXY"

# observability role defaults (plaintext) — source of that stack's pinned Loki ClusterIP.
OBSERVABILITY_DEFAULTS_PATH = os.path.join(
    REPO, "k8s", "roles", "observability", "defaults", "main.yml"
)


class Unreadable(SystemExit):
    """The probe could not read its source, so it observed nothing.

    A failed curl, ssh or kubectl read, or a read that came back empty. It exits
    `PROBE_UNREADABLE` (75) rather than 1, because 1 is the verdict "the probe looked and saw
    something bad", and a caller has to be able to tell "retry" from "broken".

    The message goes to stderr when the exception is built, because an uncaught SystemExit
    with an integer code prints nothing. `str()` still returns the message, so a caller that
    catches it can quote it.

    Attributes:
        message: what could not be read, and the transport's own error.
    """

    def __init__(self, message: str) -> None:
        self.message = message
        print(message, file=sys.stderr)
        super().__init__(PROBE_UNREADABLE)

    def __str__(self) -> str:
        return self.message


class NonJsonResponse(Unreadable):
    """A fetched body `json.loads` cannot read — an HTTP error page, in practice.

    `curl -sS` without `--fail` exits 0 on a 4xx/5xx and hands the error body back as the
    response, so a rejected query would reach `json.loads` and die as a JSONDecodeError that
    names the probe rather than the server. As an `Unreadable` it prints the server's own words
    to stderr and exits `PROBE_UNREADABLE` (75): the server answered, but not with anything the
    probe could read. A caller that can read the body (alerts' cap clamp) catches it
    and does.

    Attributes:
        url: the URL that was read.
        body: the body it returned.
    """

    def __init__(self, url: str, body: str) -> None:
        self.url = url
        self.body = body
        super().__init__(f"{url} returned a non-JSON body:\n{body.strip()}")


def curl_argv(
    url: str, timeout: float = DEFAULT_TIMEOUT, resolve: str | None = None
) -> list[str]:
    argv = ["curl", "-sS", "--max-time", str(timeout)]
    if resolve:
        argv += ["--resolve", resolve]
    argv.append(url)
    return argv


def curl_fetch(
    url: str, resolve: str | None = None, timeout: float = DEFAULT_TIMEOUT
) -> str:
    """Run the read-only curl GET and return its body.

    Raises:
        Unreadable: curl exited non-zero.
    """
    out = subprocess.run(
        curl_argv(url, timeout=timeout, resolve=resolve), capture_output=True, text=True
    )
    if out.returncode != 0:
        raise Unreadable(f"curl {url} failed: {out.stderr.strip()}")
    return out.stdout


def parse_json(url: str, body: str) -> JsonValue:
    """`body`, fetched from `url`, parsed as JSON; raises NonJsonResponse when it is not JSON."""
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        raise NonJsonResponse(url, body) from None


@dataclass(frozen=True)
class Client:
    """Reads a cluster route over the VIP-pinned edge.

    Attributes:
        fetch: The transport, `(url, resolve=None, timeout=DEFAULT_TIMEOUT) -> body`. It
            raises `Unreadable` when the read fails.
    """

    fetch: Callable[..., str] = curl_fetch

    def parsed(self, url: str, resolve: str | None = None) -> JsonValue:
        """The body at `url`, parsed as JSON.

        Raises:
            NonJsonResponse: the body is not JSON.
        """
        return parse_json(url, self.fetch(url, resolve=resolve))

    def json_object(
        self, url: str, resolve: str | None = None, timeout: float | None = None
    ) -> tuple[JsonObject, None] | tuple[None, int]:
        """The Prometheus or Loki API response at `url`, parsed as a JSON object.

        Returns (data, None) when the envelope's `status` is `success`, or
        (None, PROBE_UNREADABLE) after printing the raw body to stderr. A refused query answers
        with an error envelope and holds no result, so it is a source the probe could not read,
        as is a body that is not a JSON object.
        """
        if timeout:
            body = self.fetch(url, resolve=resolve, timeout=timeout)
        else:
            body = self.fetch(url, resolve=resolve)
        try:
            data = json.loads(body)
        except json.JSONDecodeError:
            data = None
        if not isinstance(data, dict) or data.get("status") != "success":
            print(body.strip(), file=sys.stderr)
            return None, PROBE_UNREADABLE
        return data, None


CLIENT = Client()


def k8s_endpoint(hostname: str) -> tuple[str, str | None]:
    """(base_url, curl --resolve pin) for a cluster route.

    This host's resolver bypasses the LAN DNS, so a `.local` name does not resolve to the cluster
    edge from a shell here; curl pins it to the MetalLB ingress VIP instead. Containers get the
    right answer from Pi-hole and need no pin.

    A T2 session sets HOMELAB_PROBE_VIA_PROXY=1 in its unit. The route is then plain HTTP with no
    pin: curl sends it through the session's HTTP_PROXY, and squid opens the TLS connection to
    Traefik itself, admitting only GETs on that route's paths.
    """
    host = f"{hostname}.local.{estate.domain()}"
    if os.environ.get(VIA_PROXY_ENV) == "1":
        return f"http://{host}", None
    return f"https://{host}", f"{host}:443:{estate.metallb_vip()}"


def prom_endpoint() -> tuple[str, str | None]:
    """The cluster prometheus's query-only IngressRoute endpoint."""
    return k8s_endpoint("prometheus")


def observability_loki_ip() -> str:
    """observability's Loki ClusterIP, read from the role default that pins it (plaintext).

    That Loki has no IngressRoute: it publishes a `hostPort` on 127.0.0.1 of whichever node
    it lands on, so the ClusterIP — routed on every node — is the address that works from
    both hosts. `otelq` carries the same number as its fallback.
    """
    with open(OBSERVABILITY_DEFAULTS_PATH) as f:
        for line in f:
            if line.startswith("observability_loki_cluster_ip:"):
                return line.split(":", 1)[1].strip()
    raise SystemExit(
        f"observability_loki_cluster_ip not found in {OBSERVABILITY_DEFAULTS_PATH}"
    )


def loki_endpoint(
    store: str = "homelab",
    k8s_endpoint: Callable[[str], tuple[str, str | None]] = k8s_endpoint,
    cluster_ip: Callable[[], str] = observability_loki_ip,
) -> tuple[str, str | None]:
    """(base_url, curl --resolve pin) for one of the two Loki stores.

    `homelab` is the cluster log store, behind Traefik with the VIP pin. `observability` is the
    OTEL stack's Loki, reached by ClusterIP over plain HTTP: no route, so no pin. Both
    resolvers are injectable so a caller's plan stays testable without the inventory.
    """
    if store == "observability":
        return f"http://{cluster_ip()}:3100", None
    return k8s_endpoint("loki-homelab")
