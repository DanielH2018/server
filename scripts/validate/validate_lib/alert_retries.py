"""Refuse an alert rule that posts on one bad reading and is not named here with its reason.

A bad reading that the next one clears must post nothing. A rule meets that by time alone when
its `for:` plus the `group_wait` of the route it posts through outlasts the reading. One reading
lasts `READING_S`, and longer when the expression keeps it in a window: `max_over_time(x[1h])`
holds one sample for an hour. `absent_over_time` and `min_over_time` work the other way, because
every sample of their window has to be bad, so their windows add nothing. A rule with no `for:` on
a check's verdict is refused too, because that reading stands until the next run. A failed unit, Job
or reconcile is one event that stands until something clears it, so no `for:` covers it.

A rule that time does not cover needs a row in one of two tables:

- `CONFIRMED` says where its second reading comes from;
- `SINGLE_READING` lists the alerts that post on one event, by the operator's decision.

A row no rule needs is a problem too, so neither table can go stale. The host checks behind
`CheckFailed` take their second reading on the host, and `renderer_lib/host_retries.py` refuses a
package whose check does not.
"""

import re
from collections.abc import Iterable, Mapping
from pathlib import Path

from lib import prom_duration, yaml_fast
from lib.json_types import as_object

# The slowest scrape or probe interval behind a rule: how long one bad reading stands.
READING_S = 60

_EXTENDS = re.compile(
    r"\b(?:max_over_time|last_over_time|present_over_time|sum_over_time|count_over_time"
    r"|quantile_over_time|increase|rate|irate|delta|changes|resets)\s*\("
)
# A verdict stands until its next run, so the `group_wait` alone proves nothing.
_VERDICT = re.compile(r"\b(?:homelab_check_success|homelab_check_exit_status)\b")
_LATCHED = re.compile(
    r"\b(?:homelab_systemd_unit_failed|homelab_host_reconcile_ok|kube_job_(?:status_)?failed)\b"
)
_RANGE = re.compile(r"\[(\w+)(?::\w*)?\]")

CONFIRMED: dict[str, str] = {
    "AideCheckFailed": "The check reads twice on its host (`renderer_lib/host_retries.py`).",
    "AlertmanagerNotificationsFailing": "Alertmanager retries a send itself and counts a failure when it gives up. "
    "A lost Healthchecks.io ping is left out.",
    "ArrAutoBlockFailing": "The autofix cycle runs again every 5 minutes, inside the 15-minute wait.",
    "ArrQueueNeedsReview": "The bridge reads again every 5 minutes, inside the 15-minute wait.",
    "AutheliaRepeatedWrongCodes": "Counts three refused codes.",
    "CAdvisorCoverageShortfall": "`for: 10m`; the ranges are of the counters it censuses.",
    "CheckFailed": "The check reads twice on its host (`renderer_lib/host_retries.py`).",
    "CheckNotReporting": "A check's deadline is longer than three of its runs.",
    "ClaudeTranscriptScanCouldNotRun": "The user unit runs a second time before `unit-verdict` (dotfiles) writes a failure.",
    "CloudflareDdnsUpdateFailing": "Counts more than one failed update in three cycles.",
    "ConfigarrSyncLoggedError": "Counts two pods, and a failed sync's Job runs a second.",
    "ConfigarrSyncFailed": "The Job runs a second pod, whose success clears the alert inside its `for: 10m`.",
    "CronJobNeverScheduled": "`for: 5m`; the range only keeps a job that was suspended quiet.",
    "CrowdSecAppSecVerifyFailed": "The crowdsec-jobs sidecar runs a failed job again before it exports.",
    "CrowdSecHomeAllowlistFailed": "The crowdsec-jobs sidecar runs a failed job again before it exports.",
    "CrowdSecRemoteAllowlistFailed": "The crowdsec-jobs sidecar runs a failed job again before it exports.",
    "GitHubInteractionLimitNotArmed": "The check reads twice on its host (`renderer_lib/host_retries.py`).",
    "GitHubRulesetDrift": "The check reads twice on its host (`renderer_lib/host_retries.py`).",
    "HostLogErrors": "Counts more than three lines, which one failure does not reach.",
    "K3sUpgradeJobFailed": "The Job retries its pod up to its backoff limit before it reads Failed.",
    "K8sContainerCrashLooping": "Counts more than three restarts.",
    "KarakeepTaggingFailing": "Counts more than eight failed attempts, which takes three bookmarks.",
    "LanCannotReachEdge": "Counts at least 10 unanswered checks of the last 15.",
    "LogShipperDroppingEntries": "Counts more than 3000 entries, and the shipper retries each batch.",
    "LokiDiscardingEntries": "Counts more than 3000 entries.",
    "LokiRulerNotificationsFailing": "Counts two failed sends.",
    "LongMuteLineRefused": "The bridge posts again every 5 minutes, inside the 15-minute wait.",
    "LonghornBackupHealthFailed": "The check reads twice on its host (`renderer_lib/host_retries.py`).",
    "LonghornRestoreTestFailed": "The drill retries a failed volume, and the check reads twice on its host.",
    "OtelSavingsRollupFailed": "The user unit runs a second time before `unit-verdict` (dotfiles) writes a failure.",
    "OtelSweepWatchFailed": "The user unit runs a second time before `unit-verdict` (dotfiles) writes a failure.",
    "PromotionStalled": "`for: 5m`; the range only keeps it quiet after the reboot window.",
    "RenovateLookupsFailing": "The check reads twice on its host (`renderer_lib/host_retries.py`).",
    "RenovateStopped": "The check reads twice on its host (`renderer_lib/host_retries.py`).",
    "RetentionSweepFailed": "The user unit runs a second time before `unit-verdict` (dotfiles) writes a failure.",
    "RkhunterScanFailed": "The check reads twice on its host (`renderer_lib/host_retries.py`).",
    "ScrapeTargetDown": "`for: 10m`; the range only names the service.",
    "ScrapeTargetFlapping": "Counts two outages in 30 minutes.",
    "SystemdUnitsFailed": "Each job runs twice first (`renderer_lib/host_retries.py`), Ubuntu's through the check itself.",
    "TftAssistantCrawlFailing": "Counts more than one failed hourly crawl.",
    "WarningUnresolved": "Its warning has been firing for 48 hours.",
    "WorkloadLogErrors": "Counts more than 20 lines.",
}

SINGLE_READING: dict[str, str] = {
    "ClaudeCgroupMemoryEvent": "The kernel hit the memory limit; it does not take that back.",
    "ClaudeTranscriptScanFailed": "A found credential has to be rotated whatever a second scan says.",
    "ContainerOOMKilled": "The kernel killed a process.",
    "DomainRegistrationExpiring": "A date from the registry's record. A failed lookup exports none.",
    "HomeAssistantBannedAnAddress": "One ban is the event.",
    "HostAccessRulesChanged": "One change of the sudo or ssh rules is the event.",
    "HostFilesystemRemountedReadOnly": "The kernel gave up on a disk, and writes to it are lost until someone acts.",
    "HostLoginWithUnknownKey": "One login is the event.",
    "HostOutOfMemoryKill": "The kernel killed a process.",
    "HostReconcileFailed": "A failed reconcile holds the host's updates until something clears it.",
    "K3sConfigRestartFailed": "A second restart attempt could take the control plane down again.",
    "KubernetesCredentialTaken": "One read of a Secret, or one token, is the event.",
    "KubernetesPodSessionOpened": "One session opened in a pod is the event.",
    "KubernetesRbacChangedOutsideFlux": "One change of permissions is the event.",
    "LonghornReplicasDisagree": "One corrupt replica can spread to the good one.",
    "LonghornVolumeDetachedWhileUnmounting": "One detach can have lost an app's last writes.",
    "MaintainerrErrorsFound": "Maintainerr logged an error, and its next run can be hours away.",
    "NotesAccessAnswered": "One answer on the consent page is the event.",
    "PiUndervoltage": "The firmware latched a real voltage drop that one scrape alone may catch.",
    "ProwlarrIndexersFailing": "Counts more than 8000 unavailable minutes of a week's 10080.",
    "SpeedtestDegraded": "A slow arm takes the maximum over 10h, so at least two results are slow.",
}


def group_waits(alertmanager_yml: str) -> dict[str, float]:
    """The shortest `group_wait` of any route that posts through each receiver, in seconds."""
    waits: dict[str, float] = {}

    def walk(route: Mapping, inherited: str) -> None:
        wait = route.get("group_wait", inherited)
        children = route.get("routes") or []
        for child in children:
            walk({"receiver": route.get("receiver"), **child}, wait)
        if not children:
            seconds = prom_duration.seconds(wait) or 0
            name = str(route["receiver"])
            waits[name] = min(seconds, waits.get(name, seconds))

    config: dict = as_object(yaml_fast.safe_load(alertmanager_yml), "alertmanager.yml")
    walk(config["route"], "30s")
    return waits


def reading_s(expr: str) -> float:
    """How long one bad sample can keep `expr` true, in seconds."""
    longest = 0.0
    for call in _EXTENDS.finditer(expr):
        depth, end = 1, call.end()
        while depth and end < len(expr):
            depth += {"(": 1, ")": -1}.get(expr[end], 0)
            end += 1
        for found in _RANGE.findall(expr[call.end() : end]):
            longest = max(longest, prom_duration.seconds(found) or 0)
    return READING_S + longest


def posts_on_one_reading(rule: Mapping, waits: Mapping[str, float]) -> bool:
    """Whether one bad reading can outlast the rule's `for:` and its route's `group_wait`."""
    critical = (rule.get("labels") or {}).get("severity") == "critical"
    held = prom_duration.seconds(str(rule.get("for", "0s"))) or 0
    expr = str(rule["expr"])
    if _LATCHED.search(expr) or (not held and _VERDICT.search(expr)):
        return True
    wait = waits.get("discord" if critical else "discord-warnings", 0)
    return held + wait <= reading_s(expr)


def retry_problems(
    rule_files: Iterable[Path],
    alertmanager_yml: str,
    confirmed: Mapping[str, str] = CONFIRMED,
    single_reading: Mapping[str, str] = SINGLE_READING,
) -> list[str]:
    """A problem for each alert that posts on one reading unnamed, and each row none needs.

    Args:
        rule_files: The Prometheus and Loki rule files.
        alertmanager_yml: The rendered config, for the `group_wait` of each receiver.
        confirmed: Alert names to where their second reading comes from.
        single_reading: Alert names to why one reading is enough.
    """
    waits = group_waits(alertmanager_yml)
    single: dict[str, str] = {}
    for path in rule_files:
        doc: dict = as_object(yaml_fast.safe_load(path.read_text()), path.name)
        for group in doc.get("groups") or []:
            for rule in group.get("rules") or []:
                if "alert" in rule and posts_on_one_reading(rule, waits):
                    single.setdefault(rule["alert"], path.name)
    named = {**confirmed, **single_reading}
    problems = [
        f"{file}: {alert} posts on one bad reading: give it a `for:` that outlasts the reading, "
        "or name it in scripts/validate/validate_lib/alert_retries.py with where its second reading comes from"
        for alert, file in sorted(single.items())
        if alert not in named
    ]
    problems += [
        f"scripts/validate/validate_lib/alert_retries.py: {alert} is named, and no rule of that name posts on "
        "one reading"
        for alert in sorted(named.keys() - single.keys())
    ]
    problems += [
        f"scripts/validate/validate_lib/alert_retries.py: {alert} is in both tables"
        for alert in sorted(confirmed.keys() & single_reading.keys())
    ]
    return problems
