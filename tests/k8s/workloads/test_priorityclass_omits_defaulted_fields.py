"""The PriorityClass manifest must not state a field the API server drops.

`kubectl apply` decides "configured" vs "unchanged" by a three-way merge across the manifest,
kubectl's `last-applied-configuration` annotation, and the live object. A field whose Go
struct tag is `omitempty` disappears from the live object when it holds its zero value — so
writing it explicitly puts it in two of those three places and never the third. The merge
finds a patch every time and the apply never converges.

`globalDefault: false` on a PriorityClass is exactly that field: two consecutive applies of a
file that states it both print "configured" for all four classes; with the field removed the
first converges and the second prints "unchanged".

It is worth a test rather than a comment because the field is the kind a reviewer ADDS. It
looks like explicitness — stating the default so nobody has to look it up — and the cost is
invisible unless you run the same play twice and read the changed count.

It reads the template as `_setup_render` renders it, so a field that moved behind a variable
or a macro still parses out as the API server would receive it.
"""

import pytest
from lib import yaml_fast
from lib.json_types import as_object

from _k8s_render import rendered_k8s_text

TEMPLATE = "k8s/cluster-base/priorityclass.yaml"

# Fields the API server omits from a PriorityClass when they hold their zero value. Each is
# safe to state and expensive to state. Extend this as others are found — the point is the
# class, not the one instance.
DEFAULTED_AWAY = ("globalDefault",)


def _documents() -> list[dict]:
    docs = [
        as_object(d, TEMPLATE)
        for d in yaml_fast.safe_load_all(
            rendered_k8s_text("cluster-base", "priorityclass.yaml")
        )
        if d
    ]
    assert docs, (
        f"{TEMPLATE} parsed to no documents — check the loader, not the manifest."
    )
    return docs


@pytest.mark.parametrize("field", DEFAULTED_AWAY)
def test_no_document_states_a_field_the_server_drops(field):
    offenders = [d["metadata"]["name"] for d in _documents() if field in d]
    assert not offenders, (
        f"{offenders} state {field!r} in {TEMPLATE}. The API server drops it at its zero "
        f"value, so it lands in the manifest and in kubectl's last-applied annotation but "
        f"never in the live object — and every `kubectl apply` of this file then reports "
        f"'configured' forever. Stating the default buys nothing: omitting it produces the "
        f"same scheduling behaviour and lets the apply converge."
    )
