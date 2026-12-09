"""The census row that holds a boot-enabled oneshot reaching the network to a bounded retry.

On daniel-box, `network-online.target` is reached before names resolve, because Pi-hole runs in
the cluster that is still starting. A oneshot that runs once at boot and needs the network fails
there and, with no `Restart=`, stays failed until someone restarts it by hand.

A member is a unit with `Type=oneshot`, `WantedBy=multi-user.target` and
`After=network-online.target`. It must restart on failure in `RestartMode=direct`, so its
`OnFailure=` pages once rather than on every try, under a start limit that trips: the limit's
starts, spaced by `RestartSec=`, must fit inside its interval, or the retries never stop.
"""

import re

from _row_table import Census, Subject, tracked

_DURATION = re.compile(r"(\d+)\s*(min|s)?")
_UNIT_SECONDS = {None: 1, "s": 1, "min": 60}


def _units() -> list[str]:
    return tracked(
        "hosts/components/*/units/*.service*", "hosts/components/*/templates/*.service*"
    )


def _values(text: str, key: str) -> list[str]:
    return [
        line.split("=", 1)[1].strip()
        for line in text.splitlines()
        if line.startswith(f"{key}=")
    ]


def _last(text: str, key: str) -> str | None:
    values = _values(text, key)
    return values[-1] if values else None


def _seconds(value: str | None) -> int | None:
    match = _DURATION.fullmatch(value or "")
    return int(match[1]) * _UNIT_SECONDS[match[2]] if match else None


def is_member(subject: Subject) -> int:
    text = subject.text
    return int(
        _last(text, "Type") == "oneshot"
        and "multi-user.target" in _values(text, "WantedBy")
        and any("network-online.target" in v.split() for v in _values(text, "After"))
    )


def no_bounded_retry(subject: Subject) -> list[str]:
    """What a boot-time network oneshot lacks of a retry that pages once and then gives up."""
    if not is_member(subject):
        return []
    text = subject.text
    hits = []
    if _last(text, "Restart") != "on-failure":
        hits.append(
            "does not set Restart=on-failure, so one failure at boot stays failed"
        )
    if _last(text, "RestartMode") != "direct":
        hits.append("does not set RestartMode=direct, so OnFailure= pages on every try")
    interval = _seconds(_last(text, "StartLimitIntervalSec"))
    burst = _seconds(_last(text, "StartLimitBurst"))
    spacing = _seconds(_last(text, "RestartSec"))
    if interval is None or burst is None or spacing is None:
        hits.append(
            "does not set StartLimitIntervalSec=, StartLimitBurst= and RestartSec="
        )
    elif burst * spacing >= interval:
        hits.append(
            f"retries forever: {burst} starts {spacing}s apart never fit in {interval}s"
        )
    return hits


_RENOVATE_SETUP = (
    "hosts/components/renovate-agent/templates/homelab-renovate-agent-setup.service.j2"
)
_AGENT_SETUP = "hosts/components/claude-code/units/homelab-claude-agent.service.j2"
_BG_RESUME = "hosts/components/claude-code/templates/claude-bg-resume.service.j2"


def _without(rel: str, *keys: str) -> Subject:
    """The unit at `rel` with every line assigning one of `keys` removed."""
    original = Subject(rel).text
    text = original
    for key in keys:
        text = re.sub(rf"^{key}=.*\n", "", text, flags=re.M)
    assert text != original, f"{rel} assigns none of {keys}"
    return Subject(rel, text)


def _with(rel: str, old: str, new: str) -> Subject:
    text = Subject(rel).text
    assert old in text, f"{rel} has no {old!r}"
    return Subject(rel, text.replace(old, new))


BOOT_NETWORK_ONESHOTS_RETRY = Census(
    name="boot-network-oneshots-retry-under-a-start-limit",
    reason=(
        "network-online.target is reached on daniel-box before names resolve, because "
        "Pi-hole runs in the cluster that is still starting. A oneshot enabled at boot that "
        "reaches the network fails once and stays failed, and SystemdUnitsFailed fires until "
        "someone restarts it. Set Restart=on-failure, RestartMode=direct and RestartSec= in "
        "[Service], and StartLimitIntervalSec= and StartLimitBurst= in [Unit], with "
        "StartLimitBurst x RestartSec under the interval so the retries stop."
    ),
    files=_units,
    offence=no_bounded_retry,
    red=(
        _without(_RENOVATE_SETUP, "Restart", "RestartMode", "RestartSec"),
        _without(_AGENT_SETUP, "RestartMode"),
        _without(_AGENT_SETUP, "StartLimitBurst"),
        _with(_RENOVATE_SETUP, "RestartSec=1min", "RestartSec=2min"),
    ),
    green=(
        Subject(_RENOVATE_SETUP),
        Subject(_AGENT_SETUP),
        # A boot oneshot that never orders on the network is not a member.
        Subject(
            "hosts/components/loki-route-witness/units/homelab-loki-route-witness-boot.service"
        ),
    ),
    min_matches=3,
    must_find=frozenset({_RENOVATE_SETUP, _AGENT_SETUP, _BG_RESUME}),
    allow={
        _BG_RESUME: (
            "bg_session_resume.py waits up to 300 s for api.anthropic.com to resolve before it "
            "respawns anything, and a rerun after a partial respawn would start a second "
            "supervisor in a unit that keeps its cgroup with KillMode=process"
        ),
    },
    count=is_member,
)
