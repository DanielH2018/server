"""The labels loki-homelab's streams carry, and how a LogQL stream selector matches them.

Two guards hold selectors to the streams the shippers emit:
`k8s/roles/monitor-bridge/tests/check_bodies/test_check_loki.py` for monitor-bridge's selectors and
`tests/services/scraping/test_loki_stream_labels.py` for the Loki ruler's rule files. Both read
the label vocabulary, the Pi's streams and the matcher from here, so the two cannot disagree
about what a selector selects.
"""

import re

from lib.estate import shared_vars
from lib.repo_paths import REPO

LOKI_STREAMS = shared_vars()["loki_streams"]

# The k8s pod stream vocabulary. `app` is NOT in it: a selector with app="home-assistant" matches no
# stream, and a fail-open arm reads that as nothing to report.
_LOKI_STREAM_LABELS_OBSERVED = frozenset(
    {
        "container",
        "filename",
        "job",
        "machine",
        "namespace",
        "pod",
        "service_name",
        "stream",
    }
)


def _alloy_relabel_targets():
    """The labels the Alloy config sets: `target_label` values and `stage.labels` keys.

    Derived rather than transcribed because the transcription cannot follow a rename: renaming a
    relabel target leaves the frozenset above listing a label nothing emits, so a selector using
    the NEW name is rejected while one using the dead name passes — the guard reporting the
    opposite of the truth. Internal `__foo__` labels are dropped; they never reach a stream.
    """
    cfg = (REPO / "k8s/roles/loki-homelab/templates/config/config.alloy.j2").read_text()
    found = set(re.findall(r'target_label\s*=\s*"([^"]+)"', cfg))
    for values in re.findall(r"stage\.labels\s*\{\s*values\s*=\s*\{([^}]*)\}", cfg):
        found |= set(re.findall(r"(\w+)\s*=", values))
    return {label for label in found if not label.startswith("__")}


LOKI_STREAM_LABELS = _LOKI_STREAM_LABELS_OBSERVED | _alloy_relabel_targets()

_PI_STREAMS = {
    role: {**labels, "container": "wg-easy"} if role == "pi_containers" else labels
    for role, labels in LOKI_STREAMS.items()
    if labels.get("machine") == "daniel-pi"
}


def _selector_labels(selector):
    """Label names in a LogQL stream selector — the `foo` of `{foo="bar",baz=~"qux"}`."""
    head = selector.split("}", 1)[0]
    return set(re.findall(r"(\w+)\s*(?:=~|!~|!=|=)", head))


def _selector_matches(selector, labels):
    """Whether a LogQL stream selector matches a stream carrying `labels`.

    Loki semantics: a matcher on an absent label compares against the empty string, so
    `machine!="daniel-pi"` matches a stream with no `machine` label, and a regex is anchored.
    """
    head = selector.split("}", 1)[0]
    for name, op, value in re.findall(r'(\w+)\s*(=~|!~|!=|=)\s*"([^"]*)"', head):
        got = labels.get(name, "")
        if op == "=":
            ok = got == value
        elif op == "!=":
            ok = got != value
        elif op == "=~":
            ok = re.fullmatch(value, got) is not None
        else:
            ok = re.fullmatch(value, got) is None
        if not ok:
            return False
    return True
