"""Every Longhorn PVC size must be an integer multiple of the backup block size.

Longhorn's admission webhook refuses any other size, but only at creation: a 100Mi PVC on the
16 MiB block size keeps serving and fails when a node rebuild or a restore recreates it. Both the
sizes and the block size are read from the rendered manifests.

Run: uv run pytest tests/longhorn/test_pvc_sizes_match_block_size.py
"""

import re

from _k8s_render import rendered_docs, rendered_role_docs

UNITS = {"Ki": 1024, "Mi": 1024**2, "Gi": 1024**3, "Ti": 1024**4}
SIZE_RE = re.compile(r"^(\d+)(Ki|Mi|Gi|Ti)$")
VOLUME_KINDS = frozenset({"PersistentVolumeClaim", "PersistentVolume"})

# A render that stops reaching a role leaves the suite checking fewer claims and passing.
KNOWN_SIZED_ROLES = frozenset(
    {"media-volume", "observability", "traefik", "valheim", "zot"}
)


def block_size_mib() -> str:
    """The value of the one `default-backup-block-size` Setting the `longhorn` role renders."""
    (setting,) = [
        doc
        for _role, _name, doc in rendered_role_docs("longhorn")
        if doc["kind"] == "Setting"
        and doc["metadata"]["name"] == "default-backup-block-size"
    ]
    return setting["value"]


def block_size_bytes() -> int:
    return int(block_size_mib()) * UNITS["Mi"]


def test_backup_block_size_is_a_value_longhorn_accepts() -> None:
    """Longhorn takes 2 or 16 MiB and ignores any other value, reporting success."""
    assert block_size_mib() in ("2", "16")


def _requested_size(doc: dict) -> str | None:
    """The storage quantity `doc` asks for: a claim's request, or a PV's capacity."""
    spec = doc.get("spec") or {}
    requests = (spec.get("resources") or {}).get("requests") or {}
    capacity = spec.get("capacity") or {}
    size = requests.get("storage") or capacity.get("storage")
    return str(size) if size is not None else None


def declared_sizes() -> list[tuple[str, str]]:
    """(where, size) for every volume the k8s roles declare."""
    return sorted(
        (f"{role}/{name}", size)
        for role, name, doc in rendered_docs()
        if isinstance(doc, dict)
        and doc.get("kind") in VOLUME_KINDS
        and (size := _requested_size(doc))
    )


def size_problem(where: str, size: str, block: int) -> str | None:
    """Why `size` at `where` breaks the block-size rule, or None when it holds."""
    match = SIZE_RE.match(size)
    if not match:
        return (
            f"{where} requests {size!r}, which is not a literal quantity. Every size is "
            "literal once rendered, so an expression here means the render left a variable "
            "unresolved"
        )
    if (int(match.group(1)) * UNITS[match.group(2)]) % block:
        return (
            f"{where} requests {size}, which is not an integer multiple of the "
            f"{block // UNITS['Mi']}Mi backup block size"
        )
    return None


def test_pvc_size_is_a_multiple_of_the_backup_block_size() -> None:
    block = block_size_bytes()
    unread = KNOWN_SIZED_ROLES - {where.split("/")[0] for where, _ in declared_sizes()}
    assert not unread, f"the render census no longer reaches {sorted(unread)}"
    problems = [
        problem
        for where, size in declared_sizes()
        if (problem := size_problem(where, size, block))
    ]
    assert not problems, (
        "Longhorn's admission webhook refuses to create these volumes. The existing volume "
        "keeps working, so this only fails when the volume is recreated, i.e. during a "
        "rebuild or a restore:\n" + "\n".join(problems)
    )


def test_a_non_multiple_size_fails_the_rule() -> None:
    """The rejecting half: the rule must be able to refuse a size.

    100Mi is a multiple of 2Mi and not of 16Mi — the exact kind of value the webhook refuses.
    """
    block = block_size_bytes()
    assert size_problem("x/claim", "100Mi", block), (
        "100Mi is a multiple of the configured block size, so this reject case proves nothing "
        "— pick a size that is not, or the block size changed and this test needs rewriting."
    )
    assert size_problem("x/claim", "{{ size }}", block)
    assert size_problem("x/claim", "128Mi", block) is None
