"""The notes and the database that remembers them sit on one claim, so neither is lost alone.

livesync-cli records a note it has seen before and no longer finds as deleted, and sends that
to every Obsidian device. A claim lost with only the notes on it would do that.
"""

from _k8s_render import rendered_role_docs


def _pod() -> dict:
    (deployment,) = [
        doc
        for _, _, doc in rendered_role_docs("vault-mcp")
        if doc["kind"] == "Deployment"
    ]
    return deployment["spec"]["template"]["spec"]


def _claim_folders(pod: dict, container: str) -> dict[str, tuple[str, str | None]]:
    """Each mount path of `container` that a claim backs, as (claim, folder in the claim)."""
    claims = {
        v["name"]: v["persistentVolumeClaim"]["claimName"]
        for v in pod["volumes"]
        if "persistentVolumeClaim" in v
    }
    (mounts,) = [
        c["volumeMounts"]
        for c in pod["initContainers"] + pod["containers"]
        if c["name"] == container
    ]
    return {
        m["mountPath"]: (claims[m["name"]], m.get("subPath"))
        for m in mounts
        if m["name"] in claims
    }


def test_the_daemon_keeps_its_notes_and_its_database_on_one_claim():
    folders = _claim_folders(_pod(), "livesync-cli")
    assert folders == {
        "/vault": ("vault-mcp-data", "vault"),
        "/data": ("vault-mcp-data", "db"),
    }


def test_the_server_reaches_the_notes_and_not_the_database():
    assert _claim_folders(_pod(), "vault-mcp") == {
        "/vault": ("vault-mcp-data", "vault")
    }
