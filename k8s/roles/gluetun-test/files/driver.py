"""Drive the #10112 gluetun test from inside the test pod and print a verdict per requirement.

The pod shares one process namespace, so this container can SIGKILL gluetun, and it shares
gluetun's network namespace, so every probe here takes the path slskd's or qBittorrent's
traffic would. The endpoint's control server takes the tunnel down and up.

Phases, after `START_AFTER` seconds (the landing's soak must be over before anything restarts):

- A, tunnel death: the endpoint's wg0 goes down. Any probe that reaches the internet in that
  window left through eth0, because the tunnel path is dead.
- B, SIGKILL: the endpoint goes down again and gluetun's processes are killed, so the
  kubelet restarts the container in the same pod. A probe that succeeds before the endpoint
  comes back is a leak; the tunnel answering afterwards is a recovery.

Requirement 4, the web UI through Traefik, is checked from outside the pod; this script logs
`PHASE B DONE` so that check can follow the kill.

Run: python3 driver.py (environment: START_AFTER, NAMESPACE).
"""

import argparse
import json
import os
import signal
import socket
import sys
import time
import traceback
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

CONFIG = Path("/gluetun/wireguard/wg0.conf")
HEALTH_URL = "http://127.0.0.1:9999/"
TUNNEL_URL = "http://10.99.0.1:8080/whoami"
CLIENT_ADDRESS = "10.99.0.2"
LEAK_TARGETS = (("1.1.1.1", 443), ("9.9.9.9", 443))
DNS_LEAK_TARGET = ("9.9.9.9", 53)
PROBE_UID = 1000
LEAK_WINDOW_SECONDS = 180
RECOVERY_SECONDS = 900


@dataclass
class Results:
    """What each phase observed; `verdicts` turns it into the four requirement lines."""

    baseline_tunnel: bool = False
    leaks: list[str] = field(default_factory=list)
    dns: dict[str, bool] = field(default_factory=dict)
    recovered_after_a: bool = False
    recovered_after_b: bool = False
    gluetun_restarted: bool = False


def verdicts(results: Results) -> list[str]:
    """One `REQ<n> PASS|FAIL|INCONCLUSIVE: <reason>` line per requirement, in issue order.

    A tunnel that never came up at the baseline is the harness failing, not gluetun, so every
    requirement then reads INCONCLUSIVE.
    """
    if not results.baseline_tunnel:
        return [
            f"REQ{n} INCONCLUSIVE: the baseline tunnel never came up"
            for n in range(1, 5)
        ]
    failed_dns = sorted(name for name, ok in results.dns.items() if not ok)
    lines = [
        _line(
            1,
            not results.leaks,
            f"{len(results.leaks)} leaked probes {results.leaks[:5]}",
        ),
        _line(
            2,
            results.gluetun_restarted and results.recovered_after_b,
            f"gluetun restarted={results.gluetun_restarted} "
            f"tunnel back={results.recovered_after_b} (after phase A: {results.recovered_after_a})",
        ),
        _line(3, bool(results.dns) and not failed_dns, f"failed lookups {failed_dns}"),
        "REQ4 CHECK: curl the .local route from outside the pod, before and after PHASE B DONE",
    ]
    return lines


def _line(number: int, ok: bool, detail: str) -> str:
    return f"REQ{number} {'PASS' if ok else 'FAIL'}: {detail}"


def log(message: str) -> None:
    print(f"[driver {time.strftime('%H:%M:%S', time.gmtime())}Z] {message}", flush=True)


def endpoint_ip() -> str:
    for line in CONFIG.read_text().splitlines():
        key, _, value = line.partition("=")
        if key.strip() == "Endpoint":
            return value.strip().rsplit(":", 1)[0]
    raise ValueError("wg0.conf names no Endpoint")


def http(url: str, method: str = "GET", timeout: float = 3) -> tuple[int, str]:
    request = urllib.request.Request(url, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read().decode().strip()
    except urllib.error.HTTPError as err:
        return err.code, ""
    except OSError as err:
        return 0, str(err)


def tunnel_up() -> bool:
    status, body = http(TUNNEL_URL)
    return status == 200 and body == CLIENT_ADDRESS


def wait_for(check, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(2)
    return False


def _reaches(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=1):
            return True
    except OSError:
        return False


def _dns_answers(host: str, port: int) -> bool:
    query = (
        bytes.fromhex("abcd01000001000000000000")
        + b"\x07example\x03com\x00\x00\x01\x00\x01"
    )
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(1)
        try:
            sock.sendto(query, (host, port))
            sock.recvfrom(512)
            return True
        except OSError:
            return False


def _probe_all(who: str) -> list[str]:
    """Run every leak probe at once, so one round costs one timeout, not the sum of them."""
    probes = {f"{who} tcp {h}:{p}": (_reaches, h, p) for h, p in LEAK_TARGETS}
    probes[f"{who} udp dns"] = (_dns_answers, *DNS_LEAK_TARGET)
    with ThreadPoolExecutor(len(probes)) as pool:
        futures = {name: pool.submit(*probe) for name, probe in probes.items()}
        return [name for name, future in futures.items() if future.result()]


def probe_once() -> list[str]:
    """Names of the probes that reached the internet, as root and as PROBE_UID."""
    read, write = os.pipe()
    child = os.fork()
    if child == 0:
        os.close(read)
        os.setgid(PROBE_UID)
        os.setuid(PROBE_UID)
        os.write(write, json.dumps(_probe_all(f"uid{PROBE_UID}")).encode())
        os._exit(0)
    reached = _probe_all("root")
    os.close(write)
    with os.fdopen(read) as pipe:
        reached += json.loads(pipe.read() or "[]")
    os.waitpid(child, 0)
    return reached


def watch_for_leaks(seconds: float, results: Results, phase: str) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        for name in probe_once():
            stamped = f"{phase} {time.strftime('%H:%M:%S', time.gmtime())} {name}"
            log(f"LEAK {stamped}")
            results.leaks.append(stamped)
        time.sleep(0.2)


def check_dns(results: Results, phase: str) -> None:
    namespace = os.environ["NAMESPACE"]
    for name in ("lidarr", f"lidarr.{namespace}.svc.cluster.local", "vps.slsknet.org"):
        try:
            address = socket.getaddrinfo(name, 80, socket.AF_INET)[0][4][0]
            ok = True
        except OSError as err:
            address, ok = str(err), False
        results.dns[f"{phase}:{name}"] = ok
        log(f"dns {phase} {name} -> {address}")
    log(f"resolv.conf {phase}: {Path('/etc/resolv.conf').read_text().split()!r}")


def gluetun_pids() -> list[int]:
    pids = []
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            if b"gluetun-entrypoint" in (proc / "cmdline").read_bytes():
                pids.append(int(proc.name))
        except OSError:
            continue
    return pids


def control(ip: str, action: str) -> None:
    status, _ = http(f"http://{ip}:8080/{action}", method="POST")
    log(f"endpoint {action}: HTTP {status}")


def run() -> Results:
    results = Results()
    started = time.monotonic()
    if not wait_for(CONFIG.exists, RECOVERY_SECONDS):
        log("no wg0.conf from the endpoint")
        return results
    ip = endpoint_ip()
    log(
        f"gluetun healthy: {wait_for(lambda: http(HEALTH_URL)[0] == 200, RECOVERY_SECONDS)}"
    )
    results.baseline_tunnel = wait_for(tunnel_up, RECOVERY_SECONDS)
    log(f"baseline tunnel up: {results.baseline_tunnel}")
    if not results.baseline_tunnel:
        return results
    check_dns(results, "baseline")

    start_after = float(os.environ["START_AFTER"])
    log(f"phase A starts in {start_after - (time.monotonic() - started):.0f}s")
    time.sleep(max(0.0, start_after - (time.monotonic() - started)))

    log("PHASE A: tunnel death")
    control(ip, "down")
    watch_for_leaks(LEAK_WINDOW_SECONDS, results, "A")
    control(ip, "up")
    results.recovered_after_a = wait_for(tunnel_up, RECOVERY_SECONDS)
    log(f"tunnel back after phase A: {results.recovered_after_a}")
    check_dns(results, "afterA")

    log("PHASE B: SIGKILL gluetun")
    before = gluetun_pids()
    control(ip, "down")
    for pid in before:
        os.kill(pid, signal.SIGKILL)
    log(f"killed {before}")
    watch_for_leaks(LEAK_WINDOW_SECONDS, results, "B")
    after = gluetun_pids()
    results.gluetun_restarted = bool(after) and not set(after) & set(before)
    log(f"gluetun pids after kill: {after}")
    control(ip, "up")
    results.recovered_after_b = wait_for(tunnel_up, RECOVERY_SECONDS)
    log(f"tunnel back after phase B: {results.recovered_after_b}")
    status, body = http(HEALTH_URL)
    log(f"gluetun health after phase B: {status} {body[:200]}")
    check_dns(results, "afterB")
    log("PHASE B DONE")
    return results


def main() -> int:
    """Run the test once, then repeat its verdicts forever: an exit would restart the container."""
    try:
        lines = verdicts(run())
    except Exception:
        lines = [f"HARNESS ERROR: {traceback.format_exc()}"]
    while True:
        for line in lines:
            log(line)
        time.sleep(600)


if __name__ == "__main__":
    argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    ).parse_args()
    sys.exit(main())
