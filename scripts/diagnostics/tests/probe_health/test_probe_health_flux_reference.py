"""C7's reference time for an `owner: flux` tag, against a revision that leaves the tag unchanged.

Every per-tag Kustomization tracks the shared `homelab` source, so its `revision` label moves
on every master commit. The reference must move only when the tag's own rendered content does.

The fake Prometheus holds the per-minute sample history of the tag's `gotk_resource_info`
series. Each sample carries `revision` and `CONTENT_LABEL`, the digest of the tag's rendered
content, which changes only when the tag does. A query is answered by what it means over that
history, not by a canned value:

  - `min(min_over_time(timestamp(<sel>)[..]) and on(<labels>) <sel>)`: the earliest sample
    that agrees with the newest one on `<labels>`;
  - `<sel>`: the newest sample as a vector.

Run: uv run pytest scripts/diagnostics/tests/probe_health/test_probe_health_flux_reference.py
"""

import re

from diagnostics.probe_lib import health_alerts

TAG = "peanut"
T1 = 1_000_000.0  # the tag's content first applied

CONTENT_LABEL = "content_digest"

_ON = re.compile(r"and on\(([^)]*)\)")


class FluxHistoryProm:
    """A Prometheus holding one tag's `gotk_resource_info` history.

    `revisions` is a list of `(first_reported, revision, content)`; each holds until the next
    one starts, sampled every minute up to `now`.
    """

    def __init__(self, revisions, now):
        self.revisions = revisions
        self.now = now

    def _samples(self):
        out = []
        for i, (start, revision, content) in enumerate(self.revisions):
            end = (
                self.revisions[i + 1][0]
                if i + 1 < len(self.revisions)
                else self.now + 1
            )
            labels = {
                "__name__": "gotk_resource_info",
                "customresource_kind": "Kustomization",
                "exported_namespace": "flux-system",
                "name": TAG,
                "ready": "True",
                "source_name": "homelab",
                "revision": revision,
                CONTENT_LABEL: content,
            }
            ts = start
            while ts < end:
                out.append((ts, labels))
                ts += 60
        return out

    def query(self, promql):
        assert f'name="{TAG}"' in promql
        samples = self._samples()
        newest = samples[-1][1]
        if promql.startswith("min("):
            on = _ON.search(promql)
            keys = [k.strip() for k in on.group(1).split(",")] if on else []
            first = min(
                ts for ts, lab in samples if all(lab[k] == newest[k] for k in keys)
            )
            return [{"metric": {}, "value": [self.now, str(first)]}]
        if promql.startswith("gotk_resource_info{"):
            return [{"metric": newest, "value": [self.now, "1"]}]
        raise AssertionError(f"the fake cannot answer {promql}")


def test_a_flux_reference_holds_across_a_revision_that_leaves_the_tag_unchanged():
    """An unrelated master commit keeps the reference; a change to the tag moves it."""
    t2, t3 = T1 + 420, T1 + 1200
    revisions = [
        (T1, "master@sha1:aaaa", "sha256:x"),
        (t2, "master@sha1:bbbb", "sha256:x"),
    ]
    fake = FluxHistoryProm(revisions, now=t2 + 300)
    assert health_alerts.flux_reference(TAG, fake.query) == T1

    fake = FluxHistoryProm(
        [*revisions, (t3, "master@sha1:cccc", "sha256:y")], now=t3 + 300
    )
    assert health_alerts.flux_reference(TAG, fake.query) == t3
