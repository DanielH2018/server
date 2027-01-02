"""`probe.py cert <host[:port]>` -- the leaf certificate a TLS server answers with."""

import argparse
import subprocess

from diagnostics.probe_lib.cli_parser import Subcommand
from lib import observability

# openssl has no connect timeout of its own, so a filtered port would hold the probe for minutes.
CONNECT_TIMEOUT_S = 10


def s_client_argv(target: str, sni: str | None) -> list[str]:
    """The openssl command that opens a TLS session to `target` with SNI and sends nothing.

    Args:
        target: `host` or `host:port`; the port defaults to 443.
        sni: the SNI servername, or None for the host itself.

    NB: connects to whatever DNS resolves the host to. For a Cloudflare-proxied public host that's
    the CF edge (→ the Cloudflare edge cert), NOT Traefik's origin cert — pass the origin IP as the
    target with `--sni <host>` to inspect the origin Let's Encrypt cert.
    """
    host, _, port = target.partition(":")
    name = sni or host
    return [
        "openssl",
        "s_client",
        "-connect",
        f"{host}:{port or 443}",
        "-servername",
        name,
        "-verify_hostname",
        name,
    ]


X509_ARGV = [
    "openssl",
    "x509",
    "-noout",
    "-subject",
    "-issuer",
    "-dates",
    "-fingerprint",
    "-sha256",
]


def run_cert(ns: argparse.Namespace) -> int:
    """Print the served leaf certificate's subject, issuer, validity and fingerprint.

    Raises:
        observability.Unreadable: the server sent no certificate.
        subprocess.TimeoutExpired: it did not answer within `CONNECT_TIMEOUT_S`.
    """
    s_client = s_client_argv(ns.target, ns.sni)
    if ns.dry_run:
        print(" ".join(s_client))
        print(" ".join(X509_ARGV))
        return 0
    session = subprocess.run(
        s_client,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        errors="replace",
        timeout=CONNECT_TIMEOUT_S,
    )
    decoded = subprocess.run(
        X509_ARGV, input=session.stdout, capture_output=True, text=True
    )
    if decoded.returncode != 0:
        cause = session.stderr.strip() or decoded.stderr.strip()
        raise observability.Unreadable(f"no certificate from {ns.target}: {cause}")
    print(decoded.stdout, end="")
    return 0


def _arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("target", help="host or host:port")
    parser.add_argument("--sni", help="SNI servername (defaults to host)")


CERT = Subcommand(
    name="cert",
    summary="served TLS cert subject/dates",
    help="served TLS cert details (public hosts show the CF edge cert — "
    "pass the origin IP + --sni for the origin cert)",
    arguments=_arguments,
    run=run_cert,
)
