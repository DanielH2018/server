"""The streaming half of probe.py: parsed arguments -> curl/openssl stages -> a piped run.

Split out of probe.py, which had grown to 697 lines. `plan()` turns parsed arguments into the
command pipeline a streaming subcommand runs, and `stream_pipeline()` runs one. The
subcommands that answer from an API instead never reach here — `probe.py`'s `main()` dispatches
those through the `REGISTRY` in `probe_lib/subcommands.py`. The three subcommands that only
stream, `loki-labels`, `scrutiny` and `cert`, are declared at the bottom of this module.

The runner is named `stream_pipeline`, not `run_pipeline` as it was in probe.py. Inside
`probe_lib/` a module-level `run_*` means "this module backs a subcommand":
`lib.cli_registry.package_entry_points` collects those names, and
`scripts/diagnostics/tests/probe_landing/test_probe_registry.py` asserts the set is exactly the named
subcommand backends. Moving the function in under its old name would have added this module to
that set. `main()`'s own docstring already called this path the streaming one.

The file is `curl_pipeline.py` rather than `pipeline.py` because
`scripts/deploy_tools/land_lib/pipeline.py` already holds that basename, and
`docs/reference/scripts.md` keys every row on the bare filename — see
`test_no_two_scripts_share_a_basename` in `scripts/docs/tests/test_gen_reference_scripts.py`.
"""

import argparse
import subprocess
from collections.abc import Callable, Sequence

import sys as _sys


from diagnostics.probe_lib.cli_parser import Subcommand
from lib.observability import (
    DEFAULT_TIMEOUT,
    curl_argv,
    observability_loki_ip,
    k8s_endpoint,
    loki_endpoint,
)
from diagnostics.probe_lib.core import (
    LOKI_STORE_HELP,
    LOKI_STORES,
    redact_log_secrets,
    scrutiny_url,
    since_window_ns,
    pick_loki_store,
)
from lib.obs_api import (
    loki_labels_url,
    loki_query_url,
    prom_query_url,
    prom_targets_url,
)


def plan(
    ns: argparse.Namespace,
    k8s_endpoint: Callable[[str], tuple[str, str | None]] = k8s_endpoint,
    observability_loki_ip: Callable[[], str] = observability_loki_ip,
) -> list[list[str]]:
    """Return the command pipeline (list of argv stages) for the parsed arguments `ns`.

    `k8s_endpoint(hostname) -> (base, pin)` and `observability_loki_ip() -> ip` are injected so
    all routing/URL logic is testable without SOPS or the network. Most commands are a single stage; `cert` is a two-stage
    openssl pipeline.
    """
    cmd = ns.cmd
    if cmd == "metric":
        base, pin = k8s_endpoint("prometheus")
        return [curl_argv(prom_query_url(base, ns.promql), resolve=pin)]
    if cmd == "targets":
        base, pin = k8s_endpoint("prometheus")
        return [curl_argv(prom_targets_url(base), resolve=pin)]
    if cmd == "loki-labels":
        base, pin = loki_endpoint(ns.loki, k8s_endpoint, observability_loki_ip)
        return [curl_argv(loki_labels_url(base), resolve=pin)]
    if cmd == "loki-query":
        store, note = pick_loki_store(ns.logql, ns.loki)
        if note:
            print(note, file=_sys.stderr)
        base, pin = loki_endpoint(store, k8s_endpoint, observability_loki_ip)
        start, end = since_window_ns(
            getattr(ns, "since", None), getattr(ns, "until", None)
        )
        return [
            curl_argv(
                loki_query_url(
                    base, ns.logql, ns.limit, start=start, end=end, step=ns.step
                ),
                timeout=getattr(ns, "timeout", None) or DEFAULT_TIMEOUT,
                resolve=pin,
            )
        ]
    if cmd == "scrutiny":
        base, pin = k8s_endpoint("scrutiny")
        return [curl_argv(scrutiny_url(base), resolve=pin)]
    if cmd == "cert":
        host, _, port = ns.target.partition(":")
        port = int(port) if port else 443
        return cert_stages(host, port, ns.sni or host)
    raise SystemExit(f"unknown command: {cmd}")  # pragma: no cover


def output_redaction(cmd: str) -> Callable[[str], str] | None:
    """The filter `stream_pipeline` applies to `cmd`'s raw output, or None to stream it as is.

    Only `loki-query` returns log lines, and the raw Loki body carries every credential the apps
    logged before Alloy redacted them.
    """
    return redact_log_secrets if cmd == "loki-query" else None


def stream_pipeline(
    stages: Sequence[Sequence[str]], redact: Callable[[str], str] | None = None
) -> int:
    """Run argv stages piped together (stdin of the first is closed).

    With `redact`, the last stage's stdout is read whole and printed as `redact(text)` instead
    of reaching the terminal directly; `output_redaction` names the filter for a subcommand.
    """
    prev_stdout = None
    procs = []
    for i, stage in enumerate(stages):
        last = i == len(stages) - 1
        proc = subprocess.Popen(
            stage,
            stdin=prev_stdout if prev_stdout is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE if not last or redact else None,
            stderr=subprocess.DEVNULL if not last else None,
            text=bool(last and redact),
        )
        if prev_stdout is not None:
            prev_stdout.close()
        prev_stdout = proc.stdout
        procs.append(proc)
    if redact:
        out, _ = procs[-1].communicate()
        _sys.stdout.write(redact(out))
        return procs[-1].returncode
    return procs[-1].wait()


def cert_stages(host: str, port: int, sni: str) -> list[list[str]]:
    """Open a TLS session with SNI and decode the served leaf cert.

    Two stages: the session, then the cert's subject, issuer and validity. Read-only — no data
    is sent.

    NB: connects to whatever DNS resolves `host` to. For a Cloudflare-proxied public host that's the
    CF edge (→ the Cloudflare edge cert), NOT Traefik's origin cert — pass the origin IP as the
    target with `--sni <host>` to inspect the origin Let's Encrypt cert.
    """
    s_client = [
        "openssl",
        "s_client",
        "-connect",
        f"{host}:{port}",
        "-servername",
        sni,
        "-verify_hostname",
        sni,
    ]
    x509 = [
        "openssl",
        "x509",
        "-noout",
        "-subject",
        "-issuer",
        "-dates",
        "-fingerprint",
        "-sha256",
    ]
    return [s_client, x509]


def _loki_labels_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--loki", choices=LOKI_STORES, default="homelab", help=LOKI_STORE_HELP
    )


def _cert_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("target", help="host or host:port")
    parser.add_argument("--sni", help="SNI servername (defaults to host)")


LOKI_LABELS = Subcommand(
    name="loki-labels",
    summary="Loki label names",
    help="Loki label names",
    arguments=_loki_labels_arguments,
)
SCRUTINY = Subcommand(
    name="scrutiny", summary="disk SMART summary", help="disk SMART summary"
)
CERT = Subcommand(
    name="cert",
    summary="served TLS cert subject/dates",
    help="served TLS cert details (public hosts show the CF edge cert — "
    "pass the origin IP + --sni for the origin cert)",
    arguments=_cert_arguments,
)
