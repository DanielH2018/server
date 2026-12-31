"""The prune exemption: `kustomize.toolkit.fluxcd.io/prune: disabled` on claims and Namespaces (D5.1a2).

kustomize-controller garbage-collects an object it applied once the object leaves the render.
A PersistentVolumeClaim or a Namespace dropped that way takes its data, or every object in it,
with it. C3 *Prune exemptions* therefore has the renderer label every PersistentVolumeClaim and
Namespace a tag renders, and kustomize-controller then leaves the object serving
when it leaves the render. `builders.role.texts` sets the label.
"""

PRUNE_LABEL = "kustomize.toolkit.fluxcd.io/prune"
PRUNE_DISABLED = "disabled"
# The kinds C3 exempts from prune.
EXEMPT_KINDS = frozenset({"PersistentVolumeClaim", "Namespace"})
