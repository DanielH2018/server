"""Guard: each host's FIRST DNS hop must prefer Pi-hole, keep a fallback, and never spread load.

The order of the upstream list is the whole failover mechanism, and each way to break it is silent:
a swapped order sends every lookup to Cloudflare, a dropped fallback leaves no DNS until the
cluster is up, and `rotate` or a random forward policy bypasses Pi-hole for about half the queries.

daniel-pi0 and daniel-server resolve straight from resolv.conf, and daniel-box through a local
CoreDNS forwarder, so the order is read from the rendered resolv.conf and the rendered Corefile.
"""

import re

import pytest
from _setup_render import rendered_component_text, role_context
from validate.render_lib.setup_plane import COMPONENTS
from renderer.renderer_lib import host as host_mode

_TEMPLATE = "resolv.conf.j2"

# The template is shared: a correct file plus one bad caller still resolves through Cloudflare.
# daniel-box is absent by design: its resolv.conf is 127.0.0.1; order is in its Corefile.
_PACKAGED_HOSTS = ("daniel-pi0", "daniel-server")


def _vip() -> str:
    """The Pi-hole VIP as the render resolves it, from group_vars rather than a literal.

    Pinning 10.0.0.243 here would pass while group_vars moved the VIP, and asserting the Jinja
    reference `{{ dns_k8s_vip }}` only holds while nobody renders the file.
    """
    return role_context(COMPONENTS / "pi-resolver")["dns_k8s_vip"]


_COMMENT = re.compile(r"^\s*#")


def nameserver_lines(text: str) -> list[str]:
    """The `nameserver` entries of a rendered resolv.conf, in file order, comments excluded."""
    return [
        ln.split(None, 1)[1].strip()
        for ln in text.splitlines()
        if not _COMMENT.match(ln) and ln.strip().startswith("nameserver ")
    ]


def options_line(text: str) -> str:
    """The `options` entry of a rendered resolv.conf, or an empty string when absent."""
    for ln in text.splitlines():
        if not _COMMENT.match(ln) and ln.strip().startswith("options "):
            return ln.strip()
    return ""


def order_problems(nameservers: list[str], options: str, vip: str) -> list[str]:
    """Every way the resolver order can be silently wrong. Empty list means correct."""
    problems = []
    if not nameservers:
        problems.append("no nameserver lines at all")
    elif nameservers[0] != vip:
        problems.append(f"first nameserver is {nameservers[0]!r}, not the Pi-hole VIP")
    if len(nameservers) < 2:
        problems.append("no fallback nameserver behind Pi-hole")
    if "rotate" in options.split():
        problems.append("`rotate` is set, which destroys the first-server preference")
    return problems


def test_the_shipped_resolv_conf_keeps_pihole_first() -> None:
    vip = _vip()
    for host in _PACKAGED_HOSTS:
        # The RENDERED file: a template that stopped interpolating the list renders no nameserver
        # lines, which `order_problems` reports.
        rendered = host_mode.render_host(host).files["/etc/resolv.conf"][0].decode()
        problems = order_problems(
            nameserver_lines(rendered), options_line(rendered), vip
        )
        assert not problems, (
            f"{host}'s resolv.conf order is the whole failover mechanism (see "
            f"{_TEMPLATE}, hosts/components/pi-resolver). Problems: "
            + "; ".join(problems)
        )


_VIP, _PUBLIC = "10.0.0.243", "1.1.1.1"


@pytest.mark.parametrize(
    ("nameservers", "options", "problem"),
    [
        pytest.param(
            [_PUBLIC, _VIP],
            "options timeout:2 attempts:1",
            "first nameserver is '1.1.1.1', not the Pi-hole VIP",
            id="fallback-first",
        ),
        pytest.param(
            [_VIP],
            "options timeout:2 attempts:1",
            "no fallback nameserver behind Pi-hole",
            id="no-fallback",
        ),
        pytest.param(
            [_VIP, _PUBLIC],
            "options timeout:2 attempts:1 rotate",
            "`rotate` is set, which destroys the first-server preference",
            id="rotate",
        ),
    ],
)
def test_a_wrong_resolver_order_is_flagged(
    nameservers: list[str], options: str, problem: str
) -> None:
    assert order_problems(nameservers, options, _VIP) == [problem]


# CoreDNS's forward plugin defaults to `random`, so without `policy sequential` an ordered list is a
# coin flip. Silent breaks: an inverted list, dropped public entries, `max_fails 0`.

_COREFILE = "host-corefile.j2"
_FORWARD = re.compile(r"^\s*forward\s+\.\s+(.+?)\s*\{\s*$", re.M)


def forward_upstreams(corefile: str) -> list[str]:
    """The upstream addresses a rendered Corefile's `forward .` line names, in order.

    Parsed out of the render rather than read from `k3s_host_dns_upstreams`: a template that
    stopped interpolating the variable leaves a correct variable and a forwarder pointed
    somewhere else, and reading the variable cannot tell those apart.
    """
    lines = _FORWARD.findall(corefile)
    assert len(lines) == 1, f"expected one `forward .` block, got {lines}"
    return lines[0].split()


def forward_problems(upstreams: list[str], corefile: str, vip: str) -> list[str]:
    """Every way the host forwarder's preference can be silently wrong."""
    problems = []
    if not upstreams:
        problems.append("no forward upstreams at all")
    elif upstreams[0] != vip:
        problems.append(f"first upstream is {upstreams[0]!r}, not the Pi-hole VIP")
    if len(upstreams) < 2:
        problems.append("no public fallback behind Pi-hole")
    if "policy sequential" not in corefile:
        problems.append(
            "`policy sequential` is missing, so forward load-balances at random"
        )
    if re.search(r"^\s*max_fails\s+0\s*$", corefile, re.M):
        problems.append("`max_fails 0` disables health checking entirely")
    if not re.search(r"^\s*failover\s+.*\bSERVFAIL\b", corefile, re.M):
        problems.append("a SERVFAIL from Pi-hole never reaches the public fallback")
    return problems


def test_the_live_corefile_keeps_pihole_first() -> None:
    rendered = rendered_component_text("k3s-host-dns", _COREFILE)
    problems = forward_problems(forward_upstreams(rendered), rendered, _vip())
    assert not problems, (
        "daniel-box's forward order is the whole failover mechanism (see "
        f"{_COREFILE}, k3s_host_dns_upstreams). Problems: " + "; ".join(problems)
    )


_FAILOVER = "    failover SERVFAIL REFUSED\n"


@pytest.mark.parametrize(
    ("upstreams", "corefile", "problem"),
    [
        pytest.param(
            [_VIP, _PUBLIC],
            f"max_fails 2\n{_FAILOVER}",
            "`policy sequential` is missing, so forward load-balances at random",
            id="random-policy",
        ),
        pytest.param(
            [_PUBLIC, _VIP],
            f"policy sequential\n{_FAILOVER}",
            "first upstream is '1.1.1.1', not the Pi-hole VIP",
            id="inverted-list",
        ),
        # Reads as configured, and means never marked down and never health checked.
        pytest.param(
            [_VIP, _PUBLIC],
            f"policy sequential\n    max_fails 0\n{_FAILOVER}",
            "`max_fails 0` disables health checking entirely",
            id="max-fails-zero",
        ),
        pytest.param(
            [_VIP, _PUBLIC],
            "policy sequential\nmax_fails 2\n",
            "a SERVFAIL from Pi-hole never reaches the public fallback",
            id="no-failover",
        ),
    ],
)
def test_a_wrong_forward_block_is_flagged(
    upstreams: list[str], corefile: str, problem: str
) -> None:
    assert forward_problems(upstreams, corefile, _VIP) == [problem]
