"""journald forwards at info, and the three things that must stay true when it does.

journald owns /dev/log, so rsyslog only ever sees what journald forwards. `MaxLevelSyslog`
therefore decides whether the host keeps an SSH authentication trail at all: `Accepted
publickey ... SHA256:` and every `pam_unix(...:session)` line is priority info. At `notice`
the host records none of them, even with sshd's own `LogLevel VERBOSE` set correctly.

Every failure this file catches is silent. Nothing goes red, no service restarts, no alert
fires -- a log stream simply stops, or starts, and the next person to notice is whoever needs
the records months later.
"""

import re

import pytest
from lib import yaml_fast
from lib.estate import host_vars, shared_vars
from lib.json_types import as_object
from _host_packages import HOSTS, shipped_text
from lib.repo_paths import REPO

JOURNALD_DEST = "/etc/systemd/journald.conf.d/50-homelab.conf"
FILTER_DEST = "/etc/rsyslog.d/49-homelab-info-filter.conf"
FILTER_COMPONENT = "rsyslog-filter"

# kern does NOT arrive through journald (rsyslog reads kernel messages via imklog), so dropping its
# info would remove lines from kern.log.
MUST_BE_EXEMPT = {"auth", "authpriv", "kern"}


def lists_the_filter(host: str) -> bool:
    spec: dict = as_object(
        yaml_fast.safe_load((REPO / "hosts" / host / "package.yml").read_text()),
        "package.yml",
    )
    return FILTER_COMPONENT in spec["components"]


def filter_text(host: str) -> str:
    """The filter `host` takes from its package, or nothing when it does not list one."""
    return shipped_text(host, FILTER_DEST) if lists_the_filter(host) else ""


def has_rsyslog(host: str) -> bool:
    flag = host_vars(host).get("has_rsyslog")
    return shared_vars()["has_rsyslog"] if flag is None else flag


def setting(content: str, key: str) -> str | None:
    for line in content.splitlines():
        name, _, value = line.partition("=")
        if name.strip() == key:
            return value.strip()
    return None


def exempted_facilities(filter_content: str) -> set[str]:
    """Facility names the filter refuses to discard, read from its `!=` comparisons."""
    found = set()
    for line in filter_content.splitlines():
        if line.lstrip().startswith("#"):
            continue
        parts = line.split('$syslogfacility-text != "')
        for part in parts[1:]:
            found.add(part.split('"')[0])
    return found


@pytest.mark.parametrize("host", HOSTS)
def test_journald_forwards_at_info(host: str):
    """The regression itself. `notice` here deletes the authentication trail."""
    assert setting(shipped_text(host, JOURNALD_DEST), "MaxLevelSyslog") == "info", (
        "MaxLevelSyslog is not info, so journald drops every priority-info message before "
        "rsyslog sees it -- no Accepted publickey, no pam_unix session lines, and crowdsec's "
        "auth.log source goes empty. Nothing reports this; the lines just stop."
    )


@pytest.mark.parametrize("host", [h for h in HOSTS if has_rsyslog(h)])
def test_filter_exempts_every_facility_that_bypasses_journald(host: str):
    content = filter_text(host)
    [action] = re.findall(r"^if \(\$syslogseverity >= 6\).*\{\s*(\w+)", content, re.M)
    assert action == "stop", f"{FILTER_DEST}'s info rule discards nothing"
    missing = MUST_BE_EXEMPT - exempted_facilities(content)
    assert not missing, (
        f"the filter would discard info for {sorted(missing)}. auth/authpriv carry the records "
        "this exists to deliver; kern reaches rsyslog directly (imklog) rather than through "
        "journald, so discarding it removes lines from kern.log."
    )


def filter_listing_errors(hosts, lists, rsyslog) -> list[str]:
    """Each host whose package lists the filter where `has_rsyslog` says it must not, or the
    reverse."""
    return [h for h in hosts if lists(h) != rsyslog(h)]


def test_the_filter_component_lists_exactly_on_hosts_with_rsyslog():
    """A masked rsyslog has no use for the filter, and `rsyslogd -N1` would hold the host."""
    assert lists_the_filter("daniel-server")
    assert lists_the_filter("daniel-box")
    assert not lists_the_filter("daniel-pi0")
    assert filter_listing_errors(HOSTS, lists_the_filter, has_rsyslog) == []
    assert shared_vars().get("has_rsyslog") is True, (
        "has_rsyslog has no true default in hosts/vars.yml, so a new host would list no "
        "filter while its rsyslog runs"
    )


def test_a_host_with_rsyslog_and_no_filter_is_detected():
    hosts = ["a", "b"]
    assert filter_listing_errors(hosts, lambda h: h == "a", lambda h: True) == ["b"]


@pytest.mark.parametrize("dropped", sorted(MUST_BE_EXEMPT))
def test_dropping_an_exempt_facility_is_detected(dropped: str):
    kept = MUST_BE_EXEMPT - {dropped}
    crippled = "if ($syslogseverity >= 6)" + "".join(
        f' and ($syslogfacility-text != "{f}")' for f in sorted(kept)
    )
    assert MUST_BE_EXEMPT - exempted_facilities(crippled) == {dropped}
