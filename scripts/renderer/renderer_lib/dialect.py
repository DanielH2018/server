"""The Jinja filters and tests the renderer accepts, and the walk that names a source's constructs.

`docs/adr/0028-the-renderer-supports-a-closed-jinja-subset.md` is the specification.
`environment.renderer_env` refuses any filter or test these literals do not name, and
`scripts/renderer/tests/manifests/test_renderer_dialect.py` holds every template and variable value of
the k8s roles, and the ADR's tables, to them.
"""

from typing import NamedTuple

import jinja2
from jinja2 import nodes

# DECIDED: a closed list, read by the refusal and the census, because nothing compares the
# render with Ansible's any more. (ADR-0028)
FILTERS = frozenset(
    {
        "authelia_service_rules",
        "bool",
        "capitalize",
        "default",
        "dictsort",
        "entry_port",
        "first",
        "format",
        "homepage_href",
        "homepage_widget_url",
        "in_service_tier",
        "indent",
        "ingress_probe_targets",
        "int",
        "join",
        "length",
        "list",
        "longhorn_backup_name",
        "longhorn_nobackup_claims",
        "longhorn_r2_claims",
        "longhorn_weekly_claims",
        "lower",
        "map",
        "max",
        "metrics_port",
        "min",
        "reject",
        "replace",
        "reverse",
        "scrape_jobs",
        "selectattr",
        "sort",
        "string",
        "to_json",
        "tojson",
        "trim",
        "unique",
        "upper",
        "urlencode",
    }
)
TESTS = frozenset({"defined", "equalto", "in", "none", "search"})

# Each filter that takes a test's name, and the position of that name among its arguments.
_TEST_ARGUMENT = {"select": 0, "reject": 0, "selectattr": 1, "rejectattr": 1}
_DYNAMIC = "<dynamic>"


class Construct(NamedTuple):
    """One use of a filter or a test.

    Attributes:
        kind: `filter` or `test`.
        name: The construct's name. One named by anything but a literal reads `<dynamic>`.
    """

    kind: str
    name: str


def _named(argument: nodes.Expr) -> str:
    return str(argument.value) if isinstance(argument, nodes.Const) else _DYNAMIC


def constructs(source: str) -> set[Construct]:
    """Every filter and test `source` names, one passed by name to another included.

    `map('upper')` names the filter `upper`, and `reject('search', ':')` names the test `search`.

    Raises:
        jinja2.TemplateSyntaxError: `source` does not parse.
    """
    found = set()
    for node in jinja2.Environment().parse(source).find_all((nodes.Filter, nodes.Test)):
        if isinstance(node, nodes.Test):
            found.add(Construct("test", node.name))
        else:
            found.add(Construct("filter", node.name))
            position = _TEST_ARGUMENT.get(node.name)
            if position is not None and len(node.args) > position:
                found.add(Construct("test", _named(node.args[position])))
            if node.name == "map" and node.args:
                found.add(Construct("filter", _named(node.args[0])))
    return found


def off_the_list(source: str) -> set[Construct]:
    """The constructs `source` names that the literals do not."""
    allowed = {"filter": FILTERS, "test": TESTS}
    return {c for c in constructs(source) if c.name not in allowed[c.kind]}
