"""Tests for scripts/docs/reference/hosts.py.

Fixture-driven: a synthetic service list and host_vars under tmp_path, never the real
inventory, which changes.

Run: uv run pytest scripts/docs/tests/test_gen_reference_hosts.py
"""

import re
import textwrap

from docs.reference import hosts as g
from lib.estate import Inventory
from lib.inventory_lists import host_vars_file


def _write_vars(host_vars, name, text):
    host_vars_file(name, host_vars).parent.mkdir(parents=True, exist_ok=True)
    host_vars_file(name, host_vars).write_text(text)


def _make_inventory(tmp_path):
    host_vars = tmp_path / "hosts"
    _write_vars(
        host_vars,
        "daniel-box",
        textwrap.dedent("""\
        server_ip: 10.0.0.161
        """),
    )
    _write_vars(
        host_vars,
        "daniel-pi",
        textwrap.dedent("""\
        server_ip: 10.0.0.139
        """),
    )
    services = tmp_path / "services.yml"
    services.write_text("containers_list:\n  - name: a\n  - name: b\n")
    return Inventory(host_vars=host_vars, services=services)


def test_markdown_opens_with_the_provenance_banner(tmp_path):
    inventory = _make_inventory(tmp_path)
    out = g.render_markdown(g.build_rows(inventory))
    assert out.startswith("---\n")
    assert "generated_from: scripts/docs/reference/hosts.py" in out


def test_markdown_ends_with_exactly_one_newline(tmp_path):
    """A file the end-of-file-fixer hook rewrites wedges the docs-refresh cron."""
    inventory = _make_inventory(tmp_path)
    out = g.render_markdown(g.build_rows(inventory))
    assert out.endswith("\n")
    assert not out.endswith("\n\n")


def test_every_live_host_names_its_package_with_a_nonzero_component_count():
    """Named members: a moved `hosts/` tree or `components` key fails here, not silently."""
    packages = {r["name"]: r["package"] for r in g.build_rows()}
    assert set(packages) == {"daniel-box", "daniel-pi", "daniel-pi5", "daniel-server"}
    for name, package in packages.items():
        assert re.fullmatch(rf"`homelab-{name}` \([1-9]\d* components\)", package), name
