"""The builder's staged-rollout gate: the canary's package first, the other hosts' after it reports.

Split from host_package_builder.py, which inherits `RolloutGate`. The design is
hosts/components/builder/CLAUDE.md, *The rollout gate*. A run whose changed set holds
more than one host package stages the canary's alone and opens a gate at that commit. While the
gate is open the builder builds no other host package. The gate closes when the operator's
root-owned `release` file names the gate's commit or a descendant, or when Prometheus reports
the canary at that commit or a descendant with `homelab_host_reconcile_ok` at 1. Prometheus
unreachable or silent leaves the gate open, which fails closed. Stdlib only, plus the
`host_lib` and `prom_envelope` modules the `host-lib` component installs.
"""

import json
import re
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from prom_envelope import PromAnswerError, prom_result
from host_lib import log as host_log

RELEASE = "/etc/homelab-builder/release"
# A run that changes no canary's package stages every host package at once.
# DECIDED: daniel-server is the only canary because the Pi gets no work that daniel-box or
# daniel-server could do, and daniel-box runs the builder and the signer.
CANARY_ORDER = ("daniel-server",)
NEVER_CANARY = ("daniel-pi0", "daniel-pi5", "daniel-box")
APPLIED = "homelab_host_applied_info"
RECONCILE_OK = "homelab_host_reconcile_ok"
QUERY_TIMEOUT_S = 10
_SHA = re.compile(r"[0-9a-f]{7,40}")
_HOST = re.compile(r"[a-z0-9][a-z0-9-]*")


def log(message: str) -> None:
    host_log(message, tag="homelab-builder")


# DECIDED: shared packages, the updater among them, skip the canary (operator, 2026-12-28). A bad
# updater could stop every host updating, but its cases run in systemd containers in CI, it has not
# failed this way, and a real trial needs the gate to wait for its second run.
def host_of(package: str) -> str | None:
    """The host a rendered package directory serves, None for a shared package.

    `hosts/daniel-pi0` serves daniel-pi0. `packages/homelab-updater` and `packages/homelab-tools`
    serve every host, so they sit outside the gate (*Staged rollout*).
    """
    head, _, host = package.partition("/")
    return host if head == "hosts" and host else None


def admit(
    changed: list[str], gate: dict | None, chosen: str
) -> tuple[list[str], list[str], dict | None]:
    """Split `changed` into the packages to stage now and those the gate defers.

    Args:
        changed: the package directories whose render differs from the published one.
        gate: the open gate, `{"host": ..., "sha": ...}`, or None.
        chosen: the full SHA of the commit this run builds.

    Returns:
        (staged, deferred, the gate after this run). The gate moves to `chosen` whenever the
        canary's package is staged.
    """
    hosts = [p for p in changed if host_of(p)]
    if gate is None:
        order = [h for h in CANARY_ORDER if f"hosts/{h}" in hosts]
        if len(hosts) < 2 or not order:
            return changed, [], None
        gate = {"host": order[0], "sha": chosen}
    canary_package = f"hosts/{gate['host']}"
    staged = [p for p in changed if not host_of(p) or p == canary_package]
    deferred = [p for p in changed if host_of(p) and p != canary_package]
    if canary_package in staged:
        gate = {**gate, "sha": chosen}
    return staged, deferred, gate


@dataclass(frozen=True)
class Series:
    """One instant-vector sample: its string labels and its value."""

    labels: dict[str, str]
    value: float


def parse_vector(body: object) -> list[Series]:
    """The samples of a Prometheus instant query's answer.

    Raises:
        PromAnswerError: `host_lib.prom_result` refuses `body`, or a sample is not
            `{metric, value: [time, "number"]}`.
    """
    return [_series(sample) for sample in prom_result(body)]


def _series(sample: dict) -> Series:
    metric = sample.get("metric") or {}
    pair = sample.get("value")
    if not isinstance(metric, dict) or not isinstance(pair, list) or len(pair) != 2:
        raise PromAnswerError(
            f"a sample is not {{metric, value: [time, number]}}: {sample!r:.80}"
        )
    try:
        value = float(pair[1])
    except (TypeError, ValueError) as err:
        raise PromAnswerError(f"a sample's value {pair[1]!r} is not a number") from err
    return Series({k: v for k, v in metric.items() if isinstance(v, str)}, value)


def fetch_url(url: str, timeout: float) -> bytes:
    """The body of an HTTP GET of `url`."""
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return response.read()


class RolloutGate:
    """The gate's reads, for `Builder` to inherit.

    The inheriting class supplies `git`, `state`, `config`, `release_path` and `prom_fetch`.
    """

    state: dict
    config: dict[str, str]
    release_path: Path
    prom_fetch: Callable[[str, float], bytes] | None

    def git(self, *args: str) -> str:
        raise NotImplementedError

    def close_gate(self) -> None:
        """Close the open gate when its host is no canary, or the release file or the canary's report says to."""
        gate = self.state.get("gate")
        if not gate:
            return
        if gate["host"] not in CANARY_ORDER:
            why = f"{gate['host']} is no longer a canary"
        elif self.descends(gate["sha"], self.release_text()):
            why = f"{self.release_path} names it or a descendant"
        elif self.canary_reports(gate):
            why = f"{gate['host']} reports it at reconcile_ok 1"
        else:
            return
        log(f"rollout gate at {gate['sha'][:12]} closed: {why}")
        self.state["gate"] = None

    def note_rollout(self, deferred: list[str], gate: dict | None) -> None:
        """Record the gate and the deferred packages once a run has staged or settled."""
        self.state["gate"], self.state["deferred"] = gate, deferred
        if deferred and gate:
            log(
                f"rollout gate defers {', '.join(deferred)} until {gate['host']} reports"
            )

    def release_text(self) -> str:
        """The first word of the release file, or "" when it is absent or unreadable.

        A file that exists and cannot be read is logged, because it leaves the gate open.
        """
        try:
            return (self.release_path.read_text().split() or [""])[0]
        except FileNotFoundError:
            return ""
        except OSError as exc:
            log(f"cannot read {self.release_path}: {type(exc).__name__}: {exc}")
            return ""

    def descends(self, sha: str, other: str) -> bool:
        """Whether `other`, a SHA prefix read from outside, is `sha` or descends from it.

        A commit the clone does not know is not a descendant, so the gate stays open.
        """
        if not _SHA.fullmatch(other):
            return False
        if sha.startswith(other):
            return True
        try:
            self.git("merge-base", "--is-ancestor", sha, other)
        except RuntimeError:
            return False
        return True

    def canary_reports(self, gate: dict) -> bool:
        host = gate["host"]
        if not _HOST.fullmatch(host):
            return False
        applied = self.prom(f'{APPLIED}{{host="{host}"}}')
        reconcile = self.prom(f'{RECONCILE_OK}{{host="{host}"}}')
        if applied is None or reconcile is None:
            log(
                "rollout gate stays open: no PROMETHEUS_URLS address answered with an instant vector"
            )
            return False
        if any(s.value == 1 for s in reconcile) and any(
            self.descends(gate["sha"], s.labels.get("sha", "")) for s in applied
        ):
            return True
        # Say what Prometheus holds: otherwise a gate held by a canary reporting an older SHA, or
        # none, looks held by nothing.
        shas = ",".join(s.labels.get("sha", "") for s in applied) or "none"
        oks = ",".join(f"{s.value:g}" for s in reconcile) or "none"
        log(
            f"rollout gate at {gate['sha'][:12]} stays open: {host} reports"
            f" sha={shas} reconcile_ok={oks}"
        )
        return False

    def prom(self, promql: str) -> list[Series] | None:
        """The instant-vector samples of `promql`, asking each PROMETHEUS_URLS entry in turn.

        None when none answers with an instant vector `parse_vector` accepts. The addresses come
        from builder.conf, never the clone.
        """
        fetch: Callable[[str, float], bytes] = self.prom_fetch or fetch_url
        query = urllib.parse.urlencode({"query": promql})
        for base in self.config.get("PROMETHEUS_URLS", "").split():
            try:
                return parse_vector(
                    json.loads(fetch(f"{base}/api/v1/query?{query}", QUERY_TIMEOUT_S))
                )
            except (OSError, ValueError) as exc:
                log(f"{base} did not answer {promql}: {type(exc).__name__}: {exc}")
        return None
