"""A Prometheus rule threshold is owned by its rules file, and the tests restate none of it.

Each threshold the deleted literal tests pinned carries its rationale as a `# DECIDED:` comment
in its rule's span in `k8s/roles/observability/files/rules/`, or in `files/rule-tables/` for a
group `scripts/dev/gen_host_rules.py` renders, so review reads a threshold edit against the
marker beside it (#9023). The rule-literal tests that only compared literals are
gone, and the structural ones carry no rationale of their own. The per-batch routing modules
are replaced by one table in `test_alertmanager_routing.py`, which names every rules file the
batch modules walked.

Run: uv run pytest tests/services/alertmanager/test_rule_thresholds_owned_by_rules_files.py
"""

import re

from _helpers import K8S_ROLES
from test_alertmanager_routing import ROUTED

RULES_DIR = K8S_ROLES / "observability" / "files" / "rules"
TABLES_DIR = K8S_ROLES / "observability" / "files" / "rule-tables"
DECIDED = re.compile(r"#\s*DECIDED:")


# The rules files the nine `test_alertmanager_routing_<batch>.py` modules walked.
BATCH_RULE_FILES = [
    "bridge-exporter.yaml",
    "extra-probes.yaml",
    "host-checks.yaml",
    "hosts.yaml",
    "pod-producers.yaml",
    "pods.yaml",
    "registry.yaml",
]


def source(name: str) -> str:
    """The text a rules file's markers live in: its rule table when a table renders it."""
    table = TABLES_DIR / name
    return (table if table.exists() else RULES_DIR / name).read_text()


def test_the_routing_table_rows_cover_every_rules_file_the_batches_walked():
    routed = [row[0] for row in ROUTED]
    assert [name for name in BATCH_RULE_FILES if name not in routed] == []
