"""The `homelab_check_*` series every check verdict reaches Prometheus as, and a pod exporter for them.

A check's verdict is three gauges, labelled `check="<tag>"`. This module owns their names and
HELP text:

- `homelab_check_success` is 1 when the check's latest verdict was up and 0 when it was down.
- `homelab_check_last_run_timestamp_seconds` is when that verdict was taken.
- `homelab_check_deadline_seconds` is how old that timestamp may grow before the check is stale.
  A periodic check sets it to `DEADLINE_PERIODS` of its period.

Four transports carry the series, and each stays:

1. `Exposition` below, an HTTP `/metrics` listener for a pod that runs periodic jobs. The
   listener is `MetricsEndpoint.serve`, which every exporter in a pod that mounts this file
   serves its body through. The crowdsec-jobs sidecar
   (`k8s/roles/crowdsec/files/crowdsec_jobs.py`) and autofix-bridge
   (`k8s/roles/autofix-bridge/files/autofix.py`) serve it, and each pod mounts this file at
   `lib/check_exporter.py`.
2. monitor-bridge's `k8s/roles/monitor-bridge/files/verdict_export.py`, which serves one row per
   check-table entry on its own `MetricsEndpoint` listener and imports the series from here.
3. Annotations on a ConfigMap, which kube-state-metrics exports as `kube_configmap_annotations`.
   pi-peer-backup's `pull-pi-peers.sh` writes `homelab/check-verdict` that way, and the `pods`
   rule group reads the label rather than these series.
4. Host textfiles, which node-exporter's textfile collector reads. `hosts/lib/host_lib.py:
   write_check_textfile` and `hosts/components/check-lib/files/homelab-check-lib.sh` write
   them. Those ship to hosts that do not carry this module, so they restate the names and the
   HELP text, and `k8s/roles/node-exporter/tests/test_iscsi_sessions.py` holds every textfile
   producer's HELP text equal.

The stdlib only, because the pods run the repo's pinned python image with no packages.

Typical usage example:

    exposition = check_exporter.Exposition({"job-a": 300 * check_exporter.DEADLINE_PERIODS})
    exposition.serve(port)
    exposition.record("job-a", ok=True, now=time.time())
"""

import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# One missed run is a slow job and two a hung one, so the third is the first that is not noise.
DEADLINE_PERIODS = 3

SUCCESS = (
    "homelab_check_success",
    "1 when the check's last verdict was up, 0 when down.",
)
TIMESTAMP = (
    "homelab_check_last_run_timestamp_seconds",
    "Unix time the check's last verdict was taken.",
)
DEADLINE = (
    "homelab_check_deadline_seconds",
    "Longest legitimate gap between two of the check's writes.",
)


class MetricsEndpoint(ABC):
    """A `/metrics` listener that serves whatever `body()` returns at the time of each scrape."""

    @abstractmethod
    def body(self) -> bytes:
        """The text a scrape receives."""

    def serve(self, port: int) -> ThreadingHTTPServer:
        """Serve `GET /metrics` on `port`, on all addresses, from a daemon thread.

        Returns:
          The server, already serving. A pod never stops it; a test calls `shutdown()`.

        Raises:
          OSError: the port could not be bound.
        """
        endpoint = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path.split("?", 1)[0] != "/metrics":
                    self.send_error(404)
                    return
                body = endpoint.body()
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; version=0.0.4")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                # A scrape a minute would put a line a minute into the container log.
                pass

        server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server


class Exposition(MetricsEndpoint):
    """The scrape body for periodic jobs' verdicts. A run replaces its job's row in place.

    Before a job's first run its timestamp is the exporter's start and it has no success
    series, so a restart does not read as a stale job and a job that never runs still ages
    past its deadline.
    """

    def __init__(
        self, deadlines: Mapping[str, float], started: float | None = None
    ) -> None:
        """`deadlines` maps each covered job's tag to the seconds its timestamp may age."""
        start = time.time() if started is None else started
        self._deadlines = dict(deadlines)
        self._success: dict[str, float] = {}
        self._timestamp = {tag: start for tag in self._deadlines}
        self._lock = threading.Lock()

    def record(self, tag: str, ok: bool, now: float) -> None:
        """Record the latest run of `tag`. A tag the exporter does not cover is ignored."""
        with self._lock:
            if tag in self._deadlines:
                self._success[tag] = 1.0 if ok else 0.0
                self._timestamp[tag] = now

    def body(self) -> bytes:
        """The text a scrape receives."""
        with self._lock:
            success = dict(self._success)
            timestamp = dict(self._timestamp)
        lines: list[str] = []
        for (metric, help_text), values in (
            (SUCCESS, success),
            (TIMESTAMP, timestamp),
            (DEADLINE, self._deadlines),
        ):
            if not values:
                continue
            lines += ["# HELP %s %s" % (metric, help_text), "# TYPE %s gauge" % metric]
            lines += [
                '%s{check="%s"} %r' % (metric, tag, float(value))
                for tag, value in sorted(values.items())
            ]
        return ("\n".join(lines) + "\n").encode()
