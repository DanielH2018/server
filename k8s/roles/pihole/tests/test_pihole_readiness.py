"""pihole's exec probes pass with the WAN down, and fail when a resolver answers nothing (#13146).

`pihole-dns` publishes only Ready pods, so a probe that needs a public name turns a WAN outage
into a LAN DNS outage. Each test runs every exec probe of both rendered instances, with stub
`dig` and `drill-hc` programs first on `PATH` in place of the resolvers.

Run: uv run pytest k8s/roles/pihole/tests/test_pihole_readiness.py
"""

from pathlib import Path

from _k8s_render import pod_spec, rendered_role_docs
from lib.proc_testing import fake_bin, run

# What FTL and unbound answer with no upstream.
ANSWERS_LOCAL_NAMES = """#!/bin/sh
for arg in "$@"; do
    case "$arg" in localhost|pi.hole) exit 0 ;; esac
done
exit 1
"""
ANSWERS_NOTHING = "#!/bin/sh\nexit 1\n"

EXEC_PROBES = {
    (instance, container, probe)
    for instance in ("pihole", "pihole-2")
    for container, probe in (
        ("pihole", "readinessProbe"),
        ("unbound", "readinessProbe"),
        ("unbound", "livenessProbe"),
    )
}


def _passing_probes(tmp_path: Path, stub: str) -> set[tuple[str, str, str]]:
    """Run every exec probe against `stub`, and return those that pass."""
    stub_bin = fake_bin(tmp_path / "bin", **{"dig": stub, "drill-hc": stub})
    commands = {
        (doc["metadata"]["name"], container["name"], probe): container[probe]["exec"][
            "command"
        ]
        for _role, _name, doc in rendered_role_docs("pihole")
        if doc["kind"] == "Deployment"
        for container in pod_spec(doc)["containers"]
        for probe in ("readinessProbe", "livenessProbe")
        if "exec" in container[probe]
    }
    assert set(commands) == EXEC_PROBES
    return {
        key
        for key, command in commands.items()
        if run(command, stub_bin=stub_bin).returncode == 0
    }


def test_a_dead_wan_does_not_take_dns_down(tmp_path):
    assert _passing_probes(tmp_path, ANSWERS_LOCAL_NAMES) == EXEC_PROBES


def test_a_resolver_that_answers_nothing_fails_every_probe(tmp_path):
    assert _passing_probes(tmp_path, ANSWERS_NOTHING) == set()
