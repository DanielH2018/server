"""The census row holding which extra rollouts take no restart stamp from a manifest change."""

from _row_table import Census, Subject, tracked
from lib import yaml_fast
from lib.json_types import as_object

QUIET = {
    "scrutiny": {"scrutiny-influxdb", "scrutiny-collector"},
}


def _defaults(role: str) -> str:
    return f"k8s/roles/{role}/defaults/main.yml"


def _offence(subject: Subject) -> list[str]:
    role = subject.rel.split("/")[2]
    defaults: dict = as_object(
        yaml_fast.safe_load(subject.text) or {}, "defaults/main.yml"
    )
    declared = {
        entry["name"]: entry.get("restart_on")
        for entry in defaults.get("manifests_extra_rollouts") or ()
    }
    found = [
        f"{name} is not a listed extra rollout"
        for name in sorted(QUIET.get(role, ()))
        if name not in declared
    ]
    found += [
        f"{name} takes the restart stamp: its restart_on is {declared[name]!r}, not []"
        for name in sorted(QUIET.get(role, ()))
        if name in declared and declared[name] != []
    ]
    return found


EXTRA_ROLLOUTS_RESTART_AS_DECLARED = Census(
    name="extra-rollouts-restart-as-declared",
    reason=(
        "A manifest change stamps every extra rollout with the role's restart checksum unless "
        "its entry says `restart_on: []`, which the renderer honours. scrutiny's collector "
        "re-reads a kubelet-synced ConfigMap on each cron run and its InfluxDB reads its "
        "credentials only at first-run setup, so a restart would only take InfluxDB down."
    ),
    files=lambda: tracked(*map(_defaults, sorted(QUIET))),
    offence=_offence,
    red=(
        Subject(
            _defaults("scrutiny"),
            "manifests_extra_rollouts:\n  - name: scrutiny-influxdb\n"
            "  - name: scrutiny-collector\n    restart_on: []\n",
        ),
        Subject(_defaults("scrutiny"), "manifests_extra_rollouts: []\n"),
    ),
    green=(
        Subject(
            _defaults("scrutiny"),
            "manifests_extra_rollouts:\n  - name: scrutiny-influxdb\n    restart_on: []\n"
            "  - name: scrutiny-collector\n    restart_on: []\n",
        ),
    ),
    min_matches=1,
    must_find=frozenset(map(_defaults, ("scrutiny",))),
)
