"""The renders' and the host wait's fakes for `build_tools`: no landing test renders anything or
reaches Prometheus.

`Fakes.host_targets` is what `host_wait.host_targets` answers for the merge commit, and
`Fakes.host_wait_outcome` is the (verdict, rc, detail) `host_wait.wait_for_hosts` ends the
landing with. None means every target settles. `Fakes.bundle_moved` is what
`bundle_moved.bundle_moved` answers. Each call lands in the shared `calls` list.
"""


def host_fakes(f, calls: list) -> dict:
    """The `Tools` fields that stand in for `host_wait` and `bundle_moved`."""

    def host_targets(primary, merge):
        calls.append(("host_targets", (merge,), {}))
        return list(f.host_targets)

    def wait_for_hosts(ln, targets, merge):
        calls.append(("wait_for_hosts", ([t.host for t in targets], merge), {}))
        if f.host_wait_outcome is not None:
            verdict, rc, detail = f.host_wait_outcome
            ln.finish(verdict, rc, detail)

    def bundle_moved(primary, merge):
        calls.append(("bundle_moved", (merge,), {}))
        return f.bundle_moved

    return {
        "host_targets": host_targets,
        "wait_for_hosts": wait_for_hosts,
        "bundle_moved": bundle_moved,
    }
