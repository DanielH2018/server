"""Helpers for the reconcile suites: a host's common units, shipped files and its metrics."""

from _reconcile_host import Node

TEXTFILE = "var/lib/node-exporter-textfile"
PROM = f"{TEXTFILE}/homelab_host_reconcile.prom"


def base(node: Node) -> Node:
    """The units every host package carries, plus the textfile directory the exporter owns."""
    node.unit("homelab-updater.service", policy="manual")
    node.unit("homelab-updater.timer")
    node.unit("homelab-reconcile.service", policy="manual")
    (node.root / TEXTFILE).mkdir(parents=True)
    return node


def settled(node: Node) -> None:
    """Run reconcile and require success, so the next run has a previous state."""
    result = node.run()
    assert result.returncode == 0, result.stderr


def ship(node: Node, path: str, text: str, action: str) -> None:
    """Install `text` at `path` under the root and declare `action` for it in the manifest."""
    target = node.root / path.lstrip("/")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)
    node.manifest.setdefault("activations", {})[path] = action


def live_unit(node: Node, name: str, **kwargs: str) -> None:
    node.state["units"][name] = {
        "load": "loaded",
        "active": kwargs.get("active", "active"),
        "enabled": kwargs.get("enabled", "enabled"),
    }


def metrics(node: Node) -> str:
    return (node.root / PROM).read_text()


def verbs(node: Node) -> list[list[str]]:
    """Each command that could change the host, as argv: the systemctl actions and the rest."""
    changing = [call["argv"] for call in node.calls() if call["argv"][0] != "hostname"]
    return [
        argv
        for argv in changing
        if argv[0]
        in (
            "sysctl",
            "systemd-tmpfiles",
            "locale-gen",
            "sshd",
            "squid",
            "rsyslogd",
            "ufw",
        )
        or argv[:2] in (["systemctl", "reload"], ["systemctl", "try-restart"])
        or argv[:2] == ["systemctl", "restart"]
    ]
