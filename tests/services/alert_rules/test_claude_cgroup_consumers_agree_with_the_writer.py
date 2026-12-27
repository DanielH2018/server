"""Every `claude_cgroup_*` metric the `ClaudeCgroup*` rules select is one the writer prints.

`hosts.yaml` selects by metric name what `claude-cgroup-metrics.sh` writes in another tree. A
renamed series returns an empty vector and no error, so the OOM alert would go quiet. The
promtool cases in `k8s/roles/observability/tests/rules/hosts.test.yaml` run on fixtures and
cannot notice the rename.

Run: uv run pytest tests/services/alert_rules/test_claude_cgroup_consumers_agree_with_the_writer.py
"""

import re

from _helpers import K8S_ROLES
from _setup_render import CLAUDE_CODE

WRITER = CLAUDE_CODE / "files" / "claude-cgroup-metrics.sh"
ARM = K8S_ROLES / "observability" / "files" / "rules" / "hosts.yaml"

# A sample line the script prints: a name in a comment or a `# TYPE` line does not count.
PRINTED = re.compile(r"printf '(claude_cgroup_[a-z0-9_]+)\{")
SELECTED = re.compile(r"claude_cgroup_[a-z0-9_]+(?=\{)")


def test_the_alert_arm_selects_only_metrics_the_writer_prints():
    selected = set(SELECTED.findall(ARM.read_text()))
    assert {
        "claude_cgroup_memory_pressure_stalled_usec_total",
        "claude_cgroup_memory_events_total",
    } <= selected
    printed = set(PRINTED.findall(WRITER.read_text()))
    assert selected <= printed, sorted(selected - printed)
