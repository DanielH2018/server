"""The filter census left from removing ansible-core (ADR-0029).

Every filter and test name a tracked `*.j2` uses is registered in the renderer's strict
environment: Jinja's built-ins, `renderer_lib/jinja_filters.py` and the repo's template
filters. `_jinja_env.jinja_env` renders on that set.

Run: uv run pytest tests/repo/census_rows/test_ansible_core_census.py
"""

from pathlib import Path

from jinja2 import nodes

from _helpers import REPO
from _row_table import tracked
from lib.render_guard import SHARED_TPL
from renderer.renderer_lib.environment import strict_env


def unregistered(paths: list[Path]) -> dict[str, list[str]]:
    """Each `filter <name>` or `test <name>` the strict environment lacks, with its templates."""
    env = strict_env(SHARED_TPL)
    missing: dict[str, list[str]] = {}
    for path in paths:
        for node in env.parse(path.read_text()).find_all((nodes.Filter, nodes.Test)):
            kind, table = (
                ("filter", env.filters)
                if isinstance(node, nodes.Filter)
                else ("test", env.tests)
            )
            if node.name.removeprefix("ansible.builtin.") not in table:
                missing.setdefault(f"{kind} {node.name}", []).append(str(path))
    return missing


def _templates() -> list[Path]:
    return [REPO / rel for rel in tracked("*.j2")]


def test_every_filter_and_test_a_template_uses_is_registered():
    assert unregistered(_templates()) == {}


def test_the_filter_census_reads_a_template_that_uses_regex_replace():
    """The plan names `b64encode`, which no tracked template uses."""
    env = strict_env(SHARED_TPL)
    assert any(
        node.name == "regex_replace"
        for path in _templates()
        for node in env.parse(path.read_text()).find_all(nodes.Filter)
    )


def test_a_template_naming_an_unregistered_filter_is_flagged(tmp_path):
    template = tmp_path / "bad.yaml.j2"
    template.write_text("value: {{ name | no_such_filter }}\n")
    assert unregistered([template]) == {"filter no_such_filter": [str(template)]}
