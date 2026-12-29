#!/usr/bin/env python3
"""The two Longhorn reapers are operator-invoked only; nothing may schedule them.

`scripts/backup/longhorn_reap.py backups` and `longhorn_reap.py snapshots` delete stranded
recovery points, and which ones are safe to delete depends on live state — when the
weekly tier has produced nothing, the strays are the only recovery a volume has. The k3s-host-checks
component's autonomous-role contract therefore puts scheduling either out of contract, and this guard
fails a systemd unit naming the script.

The census is STRUCTURAL, not textual. The names appear on purpose in `defaults/main.yml`
comments, in the scripts' own docstrings and in the role docs, so "the name appears nowhere under
`hosts/components/`" would fail on prose. What is forbidden is a SCHEDULE: a systemd service or
timer under a host component, plain or a `.j2` template.

A third surface arrives with target slice H2, which moves host crons into CronJobs: a rendered
k8s CronJob whose command, or a ConfigMap it mounts, names the reaper (the CronJob arm below).

Run: uv run pytest tests/longhorn/test_longhorn_reap_never_scheduled.py
"""

import json
from pathlib import Path

import pytest
from _helpers import REPO
from _k8s_render import pod_spec, rendered_docs

COMPONENTS = REPO / "hosts" / "components"
BACKUP_SCRIPTS = REPO / "scripts" / "backup"
# Both reapers are subcommands of one entry point, so its name covers either.
REAPERS = frozenset({"longhorn_reap.py"})
UNIT_SUFFIXES = (".service", ".timer", ".service.j2", ".timer.j2")


def _uncommented(text: str) -> str:
    """`text` with its comment lines dropped.

    The task walker already drops YAML comments, and a unit's comments are prose the same
    way: a comment saying "never schedule X" must not read as scheduling X.
    """
    return "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("#")
    )


def unit_texts(root: Path) -> dict[str, str]:
    """Every systemd unit under `root`, keyed `<owner>/<templates|units>/<name>`.

    Read from the source: a role keeps its units in `templates/`, a host component in `units/`
    or `templates/`. An `ExecStart=` whose command arrives through a variable stays invisible
    to this scan.
    """
    found: dict[str, str] = {}
    units = [*root.glob("*/templates/*"), *root.glob("*/units/*")]
    for unit in sorted(units):
        if unit.name.endswith(UNIT_SUFFIXES):
            found[str(unit.relative_to(root))] = _uncommented(unit.read_text())
    return found


def scheduled_reapers(root: Path) -> list[tuple[str, str]]:
    """`(where, reaper)` for every schedule naming a reaper — empty when the contract holds."""
    return [
        (where, reaper)
        for where, text in unit_texts(root).items()
        for reaper in sorted(REAPERS)
        if reaper in text
    ]


def test_both_reapers_exist_in_scripts_backup() -> None:
    """Non-vacuity: a renamed reaper would make the census below pass on nothing."""
    missing = sorted(r for r in REAPERS if not (BACKUP_SCRIPTS / r).exists())
    assert not missing, f"reaper script(s) gone or renamed: {missing}"


def test_no_host_component_schedules_a_reaper() -> None:
    """The contract itself: no unit names either reaper."""
    read = unit_texts(COMPONENTS)
    assert "k3s-host-checks/units/homelab-etcd-token-drift.service.j2" in read
    assert "failure-alert/units/homelab-retry@.service" in read
    assert scheduled_reapers(COMPONENTS) == [], (
        "a reaper is scheduled; they are operator-invoked only "
        "(hosts/components/k3s-host-checks/CLAUDE.md)"
    )


@pytest.mark.parametrize(
    "relative", ["templates/reap.service.j2", "units/reap.service"]
)
def test_a_scratch_unit_naming_a_reaper_is_flagged(
    tmp_path: Path, relative: str
) -> None:
    """Red proof: a systemd service whose ExecStart is the reaper, templated or plain."""
    path = tmp_path / "scratch" / relative
    path.parent.mkdir(parents=True)
    path.write_text(
        "[Service]\nExecStart=/srv/server/scripts/backup/longhorn_reap.py backups --apply\n"
    )
    assert scheduled_reapers(tmp_path) == [(f"scratch/{relative}", "longhorn_reap.py")]


# A CronJob that mounts a script ConfigMap names the reaper only in that ConfigMap's data.

# These must be read so an empty render cannot pass.
CRONJOB_MEMBERS = frozenset({("CronJob", "configarr")})
MOUNTED_MEMBERS = frozenset({("ConfigMap", "karakeep-archive-pruner")})


def _mounted_configmaps(pod: dict) -> set[str]:
    """The names of every ConfigMap a pod spec mounts, directly or through a projected volume."""
    names = set()
    for volume in pod.get("volumes") or []:
        if "configMap" in volume:
            names.add(volume["configMap"]["name"])
        for source in (volume.get("projected") or {}).get("sources") or []:
            if "configMap" in source:
                names.add(source["configMap"]["name"])
    return names


def cronjob_reapers(
    docs: list[dict],
) -> tuple[list[tuple[str, str]], set[tuple[str, str]]]:
    """(`(cronjob, where)` per reaper call, every `(kind, name)` read) over rendered `docs`.

    `where` is `command` for a call in a container's command or args, or `configmap/<name>` for
    a call in a mounted ConfigMap's data. A ConfigMap is looked up in the CronJob's own
    namespace, and one the render does not hold is a hit too, since its data went unread.
    """
    configmaps = {
        (d["metadata"].get("namespace"), d["metadata"]["name"]): d
        for d in docs
        if d.get("kind") == "ConfigMap"
    }
    hits, read = [], set()
    for doc in docs:
        if doc.get("kind") != "CronJob":
            continue
        name, namespace = doc["metadata"]["name"], doc["metadata"].get("namespace")
        read.add(("CronJob", name))
        pod = pod_spec(doc)
        containers = (pod.get("initContainers") or []) + (pod.get("containers") or [])
        argv = json.dumps([(c.get("command"), c.get("args")) for c in containers])
        hits += [(name, "command") for reaper in sorted(REAPERS) if reaper in argv]
        for mounted in sorted(_mounted_configmaps(pod)):
            configmap = configmaps.get((namespace, mounted))
            if configmap is None:
                # An imperatively applied ConfigMap is not in the render, so nothing read it.
                hits.append(
                    (name, f"configmap/{mounted} (not rendered, so never read)")
                )
                continue
            read.add(("ConfigMap", mounted))
            data = json.dumps(configmap.get("data") or {})
            hits += [
                (name, f"configmap/{mounted}")
                for reaper in sorted(REAPERS)
                if reaper in data
            ]
    return hits, read


def _cronjob(command: list[str], configmap: str | None = None) -> dict:
    volumes = [{"name": "s", "configMap": {"name": configmap}}] if configmap else []
    container = {"name": "job", "image": "x", "command": command}
    return {
        "kind": "CronJob",
        "metadata": {"name": "nightly", "namespace": "homelab"},
        "spec": {
            "jobTemplate": {
                "spec": {
                    "template": {
                        "spec": {"containers": [container], "volumes": volumes}
                    }
                }
            }
        },
    }


def _configmap(name: str, script: str) -> dict:
    return {
        "kind": "ConfigMap",
        "metadata": {"name": name, "namespace": "homelab"},
        "data": {"run.sh": script},
    }


def test_no_k8s_cronjob_runs_a_reaper() -> None:
    """The tree: no rendered CronJob, nor any ConfigMap one mounts, names a reaper."""
    hits, read = cronjob_reapers([doc for _, _, doc in rendered_docs()])
    assert hits == [], (
        f"a CronJob runs a reaper; they are operator-invoked only: {hits}"
    )
    missing = (CRONJOB_MEMBERS | MOUNTED_MEMBERS) - read
    assert not missing, f"the CronJob arm never read {sorted(missing)}"


@pytest.mark.parametrize(
    ("command", "configmap", "hit"),
    [
        pytest.param(
            ["python3", "/repo/scripts/backup/longhorn_reap.py", "backups"],
            None,
            "command",
            id="in-the-command",
        ),
        pytest.param(
            ["sh", "/scripts/run.sh"],
            "nightly-script",
            "configmap/nightly-script",
            id="in-a-mounted-script",
        ),
        pytest.param(
            ["sh", "/scripts/run.sh"],
            "applied-by-a-task",
            "configmap/applied-by-a-task (not rendered, so never read)",
            id="in-a-script-the-render-does-not-hold",
        ),
    ],
)
def test_a_cronjob_that_can_run_a_reaper_is_flagged(
    command: list[str], configmap: str | None, hit: str
) -> None:
    script = _configmap("nightly-script", "python3 longhorn_reap.py snapshots --apply")
    docs = [_cronjob(command, configmap), script]
    assert cronjob_reapers(docs)[0] == [("nightly", hit)]
