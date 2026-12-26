"""Which service owns each scrape job, as the rule `homelab:scrape_job_service:info` states it."""

import re

from _helpers import K8S_ROLES
from lib import yaml_fast
from lib.json_types import as_object

MAPPING = "homelab:scrape_job_service:info"
SCRAPE_RULES = K8S_ROLES / "observability" / "files" / "rules" / "scrape-targets.yaml"
ROW = re.compile(
    r'label_replace\(last_over_time\(up(?:\{job=~"([^"]+)"\})?\[30m\]\),'
    r' "service", "([^"]+)", "", ""\)'
)


def scrape_rules() -> list[dict]:
    """Every rule of the shipped `scrape-targets.yaml`, in file order."""
    doc: dict = as_object(
        yaml_fast.safe_load(SCRAPE_RULES.read_text()), SCRAPE_RULES.name
    )
    [group] = doc["groups"]
    return group["rules"]


def job_rows(rules: list[dict]) -> list[tuple[str, str]]:
    """The mapping's (job, service) pairs in order, without the last line, which takes any job.

    Raises:
        AssertionError: a line is not in a form this reads, or the last one names a job.
    """
    [expr] = [str(rule["expr"]) for rule in rules if rule.get("record") == MAPPING]
    rows = ROW.findall(expr)
    assert len(rows) == expr.count("label_replace("), f"cannot read a line of {MAPPING}"
    *named, last = rows
    assert last == ("", "unmapped"), f"{MAPPING} ends in {last}, not in the catch-all"
    return [(job, service) for jobs, service in named for job in jobs.split("|")]


def scrape_job_services() -> dict[str, str]:
    """Each mapped scrape job's service, from the shipped rules."""
    return dict(job_rows(scrape_rules()))
