"""Which secrets the cluster render names, and where Flux substitutes each one."""

from dataclasses import dataclass

from lib import secret_store, yaml_fast


@dataclass(frozen=True)
class Placement:
    """One resource of the cluster render that Flux substitutes into, parsed.

    Attributes:
        where: The resource as `<directory>/<file> <Kind>/<name>`.
        document: The resource, each reference as `${key}`.
        keys: The secrets it references.
    """

    where: str
    document: object
    keys: frozenset[str]


@dataclass(frozen=True)
class ClusterUse:
    """What the cluster render does with the secrets.

    Attributes:
        keys: Every secret a placeholder names.
        standalone: The subset of `keys` with a standalone use somewhere.
        placements: Each resource Flux substitutes a secret into.
        whole: The secrets a `render_sops_manifests` entry names. Each ships in the binary
            format.
    """

    keys: frozenset[str] = frozenset()
    standalone: frozenset[str] = frozenset()
    placements: tuple[Placement, ...] = ()
    whole: frozenset[str] = frozenset()


def cluster_use(tags: list[str] | None = None) -> ClusterUse:
    """The uses in a placeholder render of `tags`, or of every k8s render target.

    The renderer is imported here rather than at the top, so a command that needs no render
    never pays for loading it.

    Raises:
        RenderError: A template fails to render.
    """
    from renderer.renderer_lib.cluster import select_tags
    from renderer.renderer_lib.placeholders import (
        Sentinels,
        documents,
        references,
        render_placeholders,
        substitution_disabled,
    )

    keys = secret_store.names()
    render = render_placeholders(select_tags(tags), keys)
    referenced = frozenset().union(*render.key_sets.values())
    sentinels = Sentinels(keys)
    whole = frozenset().union(
        *(
            sentinels.key_set({entry: text or "" for entry, text in files.items()})
            for files in render.sops_manifests.values()
        )
    )
    standalone = frozenset().union(*render.standalone.values()) & referenced
    placements = tuple(
        Placement(f"{directory}/{name} {resource}", yaml_fast.safe_load(text), held)
        for tag in render.tags
        for directory, files in sorted(tag.directories().items())
        if render.key_sets.get(directory)
        for name, rendered in sorted(files.items())
        for resource, text in documents(rendered)
        if not substitution_disabled(text)
        and (held := frozenset(references(text)) & referenced)
    )
    return ClusterUse(referenced, standalone, placements, whole)
