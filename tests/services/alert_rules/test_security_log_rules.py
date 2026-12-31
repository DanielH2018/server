"""The log rules on a login, a permission, a lost disk or a failed clean-up count the event alone.

LogQL has no `promtool test rules`, so each rule's own line filters run here over line shapes taken
from the live streams. An audit line's fields are in the order the API server writes them, and the
three k3s objects are the ones it patches at start.

Run: uv run pytest tests/services/alert_rules/test_security_log_rules.py
"""

import base64
import hashlib
import json
import re

import pytest

from _helpers import K8S_ROLES
from _k8s_render import rendered_docs
from lib import yaml_fast
from lib.estate import host_vars
from lib.repo_paths import REPO
from lib.json_types import as_object

LOG_RULES = K8S_ROLES / "loki-homelab" / "files" / "rules" / "homelab-logs.yaml"
LINE_FILTER = re.compile(r"(\|=|!=|\|~|!~) `([^`]+)`")

ADMIN = "system:admin"
FLUX = "system:serviceaccount:flux-system:kustomize-controller"
SUPERVISOR = "system:k3s-supervisor"
CCM = "k3s-cloud-controller-manager"


def _line(
    user: str,
    name: str = "soak",
    resource: str = "clusterrolebindings",
    *,
    borrowed: str | None = None,
) -> str:
    """One successful RBAC patch as the audit log writes it."""
    event = {
        "kind": "Event",
        "verb": "patch",
        "user": {"username": user, "groups": ["system:authenticated"]},
        **({"impersonatedUser": {"username": borrowed}} if borrowed else {}),
        "userAgent": "deploy@node",
        "objectRef": {
            "resource": resource,
            "name": name,
            "apiGroup": "rbac.authorization.k8s.io",
        },
        "responseStatus": {"metadata": {}, "code": 200},
    }
    return json.dumps(event, separators=(",", ":"))


def _expr(rule: str) -> str:
    doc: dict = as_object(yaml_fast.safe_load(LOG_RULES.read_text()), "rules")
    [group] = doc["groups"]
    [found] = [r for r in group["rules"] if r["alert"] == rule]
    return found["expr"]


def _counted(rule: str, line: str) -> bool:
    """Whether any arm of the rule counts the line. Every filter of an arm must pass."""
    arms = [LINE_FILTER.findall(arm) for arm in _expr(rule).split(" or sum")]
    assert all(arms), f"{rule}: an arm holds no line filter"
    return any(
        all(
            bool(re.search(value, line) if "~" in op else value in line)
            != op.startswith("!")
            for op, value in filters
        )
        for filters in arms
    )


@pytest.mark.parametrize(
    "line",
    [
        _line(ADMIN),
        _line(ADMIN, borrowed=FLUX),
        _line(ADMIN, CCM, borrowed=SUPERVISOR),
        _line(ADMIN, CCM),
        _line(SUPERVISOR),
        _line(SUPERVISOR, f"{CCM}-extra"),
        _line(SUPERVISOR, f"my-{CCM}"),
    ],
    ids=[
        "a-person",
        "a-person-as-flux",
        "a-person-as-k3s",
        "a-person-on-a-k3s-object",
        "k3s-another-object",
        "k3s-a-longer-name",
        "k3s-a-prefixed-name",
    ],
)
def test_a_write_the_rule_reports(line):
    assert _counted("KubernetesRbacChangedOutsideFlux", line)


@pytest.mark.parametrize(
    "line",
    [
        _line(FLUX),
        _line("system:apiserver"),
        _line(SUPERVISOR, CCM),
        _line(SUPERVISOR, f"{CCM}-auth-delegator"),
        _line(SUPERVISOR, f"{CCM}-authentication-reader", "rolebindings"),
    ],
    ids=["flux", "apiserver", "k3s-ccm", "k3s-delegator", "k3s-reader"],
)
def test_a_write_the_rule_leaves_out(line):
    assert not _counted("KubernetesRbacChangedOutsideFlux", line)


TRAEFIK = "system:serviceaccount:homelab:traefik-ingress-controller"


def _request(
    user: str,
    verb: str = "get",
    code: int = 200,
    resource: str = "secrets",
    sub: str = "",
) -> str:
    """One request for a credential as the audit log writes it."""
    event = {
        "kind": "Event",
        "verb": verb,
        "user": {"username": user, "groups": ["system:authenticated"]},
        "objectRef": {
            "resource": resource,
            "namespace": "homelab",
            "name": "soak",
            "apiVersion": "v1",
            **({"subresource": sub} if sub else {}),
        },
        "responseStatus": {"metadata": {}, "code": code},
    }
    return json.dumps(event, separators=(",", ":"))


@pytest.mark.parametrize(
    "line",
    [
        _request(ADMIN),
        _request(TRAEFIK),
        _request(TRAEFIK, "list"),
        _request(f"{FLUX}-2"),
        _request(ADMIN, "create", 201, "serviceaccounts", "token"),
        _request(FLUX, "create", 201, "serviceaccounts", "token"),
        _request(ADMIN, "update", 200, "certificatesigningrequests", "approval"),
    ],
    ids=[
        "a-person",
        "a-watcher-that-gets",
        "a-watcher-that-lists",
        "a-longer-name",
        "a-person-makes-a-token",
        "flux-makes-a-token",
        "a-person-approves-a-certificate",
    ],
)
def test_a_credential_request_the_rule_reports(line):
    assert _counted("KubernetesCredentialTaken", line)


@pytest.mark.parametrize(
    "line",
    [
        _request(FLUX),
        _request(TRAEFIK, "watch"),
        _request(ADMIN, code=403),
        _request(ADMIN, "delete"),
        _request("system:node:daniel-pi5", "create", 201, "serviceaccounts", "token"),
        _request(ADMIN, resource="configmaps"),
    ],
    ids=[
        "flux",
        "a-watcher-that-watches",
        "refused",
        "a-delete",
        "a-node-for-its-pod",
        "not-a-secret",
    ],
)
def test_a_credential_request_the_rule_leaves_out(line):
    assert not _counted("KubernetesCredentialTaken", line)


@pytest.mark.parametrize(
    ("line", "counted"),
    [
        (_request(ADMIN, "get", 101, "pods", "exec"), True),
        (_request(ADMIN, "create", 101, "pods", "portforward"), True),
        (_request(ADMIN, "create", 403, "pods", "exec"), False),
        (_request(ADMIN, "get", 200, "pods", "log"), False),
    ],
    ids=["exec", "port-forward", "refused", "logs"],
)
def test_a_pod_session_is_counted_and_a_log_read_is_not(line, counted):
    assert _counted("KubernetesPodSessionOpened", line) == counted


# source-controller may read Secrets, for a private source, and reads none, so a read by it pages.
FLUX_ACCOUNTS_THAT_READ_NONE = {"system:serviceaccount:flux-system:source-controller"}


def _secret_readers() -> set[str]:
    """Every ServiceAccount a rendered role lets read Secrets, as the audit log names it."""
    docs = [doc for _role, _tpl, doc in rendered_docs()]
    granting = {
        (d["kind"], d["metadata"]["name"], d["metadata"].get("namespace"))
        for d in docs
        if d["kind"] in {"Role", "ClusterRole"}
        for rule in d.get("rules") or []
        if {"secrets", "*"} & set(rule.get("resources", []))
        and {"", "*"} & set(rule.get("apiGroups", []))
        and {"get", "list", "watch", "*"} & set(rule.get("verbs", []))
    }
    return {
        f"system:serviceaccount:{subject['namespace']}:{subject['name']}"
        for d in docs
        if d["kind"] in {"RoleBinding", "ClusterRoleBinding"}
        and (
            d["roleRef"]["kind"],
            d["roleRef"]["name"],
            d["metadata"].get("namespace") if d["roleRef"]["kind"] == "Role" else None,
        )
        in granting
        for subject in d.get("subjects") or []
        if subject["kind"] == "ServiceAccount"
    }


def test_every_account_a_role_lets_read_secrets_is_known_to_the_rule():
    readers = _secret_readers()
    assert TRAEFIK in readers
    paging = {
        user
        for user in readers
        if _counted("KubernetesCredentialTaken", _request(user, "watch"))
    }
    assert paging == FLUX_ACCOUNTS_THAT_READ_NONE


def _login(method: str, fingerprint: str = "") -> str:
    key = f": ED25519 {fingerprint}" if fingerprint else ""
    return (
        "2026-12-28T16:10:50.920968+00:00 daniel-box sshd-session[4184576]: "
        f"Accepted {method} for ubuntu from 10.0.0.9 port 47602 ssh2{key}"
    )


def _fingerprint(public_key: str) -> str:
    blob = base64.b64decode(public_key.split()[1])
    digest = base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
    return f"SHA256:{digest}"


def _declared_login_keys() -> dict[str, str]:
    """The public keys the repo lets log in on daniel-box or daniel-server."""
    component = REPO / "hosts/components/claude-code/component.yml"
    declared: dict = as_object(
        yaml_fast.safe_load(component.read_text()), component.name
    )
    return {
        "daniel-box": host_vars("daniel-box")["ssh_machine_key"],
        "daniel-server": host_vars("daniel-server")["ssh_machine_key"],
        "claude": declared["defaults"]["claude_agent_peer_public_key"],
    }


@pytest.mark.parametrize("name", ["daniel-box", "daniel-server", "claude"])
def test_a_login_with_a_declared_key_does_not_page(name):
    line = _login("publickey", _fingerprint(_declared_login_keys()[name]))
    assert not _counted("HostLoginWithUnknownKey", line)


@pytest.mark.parametrize(
    "line",
    [
        _login("publickey", "SHA256:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"),
        _login("password"),
    ],
    ids=["another-key", "a-password"],
)
def test_another_login_pages(line):
    assert _counted("HostLoginWithUnknownKey", line)


def test_a_sudo_line_that_quotes_a_login_does_not_page():
    line = (
        "2026-12-28T16:10:50.920968+00:00 daniel-box sudo[12]: ubuntu : TTY=pts/1 ; "
        "USER=root ; COMMAND=/usr/bin/grep sshd: Accepted password /var/log/auth.log"
    )
    assert not _counted("HostLoginWithUnknownKey", line)


def _pi_login(address: str) -> str:
    return (
        "type=USER_START msg=audit(1798671742.326:45912): pid=511388 uid=0 auid=1000 ses=620 "
        'subj=unconfined msg=\'op=PAM:session_open grantors=pam_unix acct="ubuntu" '
        f'exe="/usr/lib/openssh/sshd-session" hostname={address} addr={address} '
        "terminal=ssh res=success'"
    )


def test_a_login_on_the_small_pi_pages_unless_it_comes_from_daniel_box():
    known = host_vars("daniel-box")["server_ip"]
    assert not _counted("HostLoginWithUnknownKey", _pi_login(known))
    assert _counted("HostLoginWithUnknownKey", _pi_login("10.0.0.9"))


def _write(
    program: str,
    key: str = "actions",
    call: str = "syscall=87 success=yes exit=0 a0=7ffd1c2a a1=0 a2=1f",
) -> str:
    return (
        f"type=SYSCALL msg=audit(1798471571.882:51948): arch=c000003e {call} a3=0 items=1 "
        f'uid=0 comm="x" exe="{program}" subj=unconfined key="{key}"'
    )


_COREUTILS = "/usr/lib/cargo/bin/coreutils/x"


@pytest.mark.parametrize(
    ("line", "paged"),
    [
        (_write("/usr/bin/vim.basic", "actions"), True),
        (_write("/usr/bin/chmod", "sshd"), True),
        (_write("/usr/bin/dpkg", "sshd"), False),
        (_write("/usr/sbin/usermod", "identity"), False),
        (
            _write(_COREUTILS, call="syscall=92 success=yes exit=0 a0=5c1d a1=0 a2=0"),
            False,
        ),
        (
            _write(
                _COREUTILS, call="syscall=90 success=yes exit=0 a0=5c1d a1=120 a2=0"
            ),
            False,
        ),
        (
            _write(
                _COREUTILS, call="syscall=90 success=yes exit=0 a0=5c1d a1=1b6 a2=0"
            ),
            True,
        ),
        (
            _write(
                _COREUTILS,
                call="syscall=263 success=no exit=-2 a0=ffffff9c a1=5c1d a2=0",
            ),
            False,
        ),
        (
            _write(
                _COREUTILS,
                call="syscall=257 success=no exit=-13 a0=ffffff9c a1=5c1d a2=241",
            ),
            True,
        ),
    ],
    ids=[
        "sudoers",
        "sshd",
        "a-package",
        "an-account-file",
        "owner-root",
        "mode-0440",
        "mode-0666",
        "no-such-file",
        "a-refused-write",
    ],
)
def test_a_change_of_the_sudo_or_ssh_rules_pages_unless_a_package_made_it(line, paged):
    assert _counted("HostAccessRulesChanged", line) == paged


CLOSED_WHILE_UNMOUNTING = [
    "EXT4-fs error (device sdc): ext4_put_super:1317: comm umount: Couldn't clean up the journal",
    "EXT4-fs (sdc): Remounting filesystem read-only",
]
LOST_WHILE_IN_USE = [
    "EXT4-fs (sdp): Remounting filesystem read-only",
    "EXT4-fs error (device sdp) in ext4_dirty_inode:6564: IO failure",
]


@pytest.mark.parametrize(
    ("lines", "paged"),
    [
        (CLOSED_WHILE_UNMOUNTING, False),
        (LOST_WHILE_IN_USE, True),
        (CLOSED_WHILE_UNMOUNTING + LOST_WHILE_IN_USE, True),
    ],
    ids=["a-planned-restart", "a-lost-volume", "a-lost-volume-in-a-restart"],
)
def test_a_volume_closed_by_a_restart_does_not_hide_a_lost_one(lines, paged):
    expr = _expr("HostFilesystemRemountedReadOnly")
    [(_, counted)] = LINE_FILTER.findall(expr)
    mark = re.search(r'if contains "(\w+)" __line__ }}-1{{ else }}1{{ end }}', expr)
    assert mark
    total = sum(
        -1 if mark[1] in line else 1 for line in lines if re.search(counted, line)
    )
    assert (total > 0) == paged


@pytest.mark.parametrize(
    ("line", "counted"),
    [
        ("\x1b[31m[ERROR]\x1b[39m [RuleExecutorService] Rule run failed", True),
        ("[FATAL] [CollectionWorkerService] Delete refused", True),
        ("[WARN] [RuleExecutorService] Skipped one item", False),
        (
            "[ERROR] [NotificationService] Fetching Notification configurations failed",
            False,
        ),
        (
            "[ERROR] [GracefulShutdownService] [http-terminator] Server is not running.",
            False,
        ),
    ],
)
def test_a_maintainerr_error_counts_unless_a_stop_wrote_it(line, counted):
    prefix = "[maintainerr] | 20/12/2026 01:41:17  "
    assert _counted("MaintainerrErrorsFound", prefix + line) == counted


def test_every_audit_key_is_read_by_the_rule_or_left_to_aide():
    """usermod writes the account files about once a day, so the weekly AIDE run judges those."""
    template = REPO / "hosts/components/host-hardening/templates"
    keys = set(re.findall(r" -k (\S+)", (template / "hardening.rules").read_text()))
    assert "sshd" in keys
    read = {
        key
        for key in keys
        if _counted("HostAccessRulesChanged", _write("/usr/bin/vim.basic", key))
    }
    assert keys - read == {"identity"}


@pytest.mark.parametrize(
    ("method", "status", "paged"),
    [("POST", 200, True), ("GET", 200, False), ("POST", 401, False)],
)
def test_an_answer_on_the_consent_page_pages_and_a_view_of_it_does_not(
    method, status, paged
):
    line = json.dumps(
        {
            "DownstreamStatus": status,
            "RequestMethod": method,
            "RequestPath": "/api/oidc/consent",
        },
        separators=(",", ":"),
    )
    assert _counted("NotesAccessAnswered", line) == paged
