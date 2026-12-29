"""Authelia's users database holds four users, and one bug would make them the same account.

`claude-ui` is the identity the headless UI tier logs in as, so it can reach the
`two_factor` services (code-server, n8n, longhorn) without a code typed off a phone. Each
user's argon2 digest is its own SOPS key, `authelia_password_argon2` and its three siblings. A
template line that reads the wrong key hands two users one password, and nothing about that
presents as a failure. Both accounts log in, both render their UIs, and the operator's
password silently opens the tier that exists to be revocable on its own.
"""

import pytest
from lib import yaml_fast
from _helpers import K8S_ROLES
from _authelia_render import authelia_doc, pod_spec
from _k8s_render import render_role_template
from lib.json_types import as_object
from lib.render_context import render_context
from renderer.renderer_lib.placeholders import Sentinels, placeholder_vars

OPERATOR_PLACEHOLDER = "$argon2id$v=19$m=65536,t=3,p=4$operator"
CLAUDE_PLACEHOLDER = "$argon2id$v=19$m=65536,t=3,p=4$claudeui"
AGENT_PLACEHOLDER = "$argon2id$v=19$m=65536,t=3,p=4$claudeagent"
UNIX_PLACEHOLDER = "$argon2id$v=19$m=65536,t=3,p=4$claudeunix"


def users_database(secret: dict) -> dict:
    """The `users_database.yml` inside the `authelia-config` Secret: username -> user."""
    raw = secret["stringData"]["users_database.yml"]
    database: dict = as_object(yaml_fast.safe_load(raw), "users_database.yml")
    return database["users"]


def carries_none_of(user, privileged):
    """True when the user is in none of the `privileged` groups."""
    return not set(user.get("groups") or []) & set(privileged)


def test_a_user_in_a_privileged_group_is_flagged():
    assert not carries_none_of({"groups": ["dev", "admins"]}, {"admins"})


ROLE = K8S_ROLES / "authelia"


def test_the_browser_accounts_are_rendered_in_none_of_the_operators_groups():
    """Grafana maps `admins` to Admin and Headlamp binds `oidc:admins`; see the role defaults.

    The groups to keep it out of are the operator's own, read from the render, so a group
    added to the operator later is covered without editing this test.
    """
    live_users = users_database(authelia_doc("Secret", "authelia-config"))
    ctx = render_context(ROLE, strict=True)
    browsers = {ctx["authelia_k8s_agent_user"], ctx["authelia_k8s_claude_unix_user"]}
    assert browsers <= live_users.keys(), (
        f"a homelab-ui login needs each of these accounts; found {sorted(live_users)}"
    )
    operator_groups = {
        g
        for name, u in live_users.items()
        if name not in browsers
        for g in u.get("groups") or []
    }
    assert "admins" in operator_groups, "the operator is no longer in `admins`"
    for name in browsers:
        assert carries_none_of(live_users[name], operator_groups), live_users[name]


def test_each_user_renders_the_digest_resolved_for_that_user():
    """Whether one hash fills both accounts, which the stubbed render cannot show.

    Each user's digest is its own SOPS key. Rendering with a different placeholder in each
    says which key reaches which account: a block reading the
    operator's variable gives both users one password, and a swap gives each the other's.
    """
    operator = "operator"
    ctx = render_context(ROLE, strict=True)
    claude, agent = ctx["authelia_k8s_claude_user"], ctx["authelia_k8s_agent_user"]
    unix = ctx["authelia_k8s_claude_unix_user"]
    secret: dict = as_object(
        yaml_fast.safe_load(
            render_role_template(
                "authelia",
                "config-secret.yaml",
                {
                    "authelia_user": operator,
                    "authelia_k8s_manage_claude_user": True,
                    "authelia_k8s_manage_agent_user": True,
                    "authelia_password_argon2": OPERATOR_PLACEHOLDER,
                    "authelia_claude_password_argon2": CLAUDE_PLACEHOLDER,
                    "authelia_agent_password_argon2": AGENT_PLACEHOLDER,
                    "authelia_claude_unix_password_argon2": UNIX_PLACEHOLDER,
                },
            )
        ),
        "authelia config-secret.yaml",
    )
    assert {
        name: user["password"] for name, user in users_database(secret).items()
    } == {
        operator: OPERATOR_PLACEHOLDER,
        claude: CLAUDE_PLACEHOLDER,
        agent: AGENT_PLACEHOLDER,
        unix: UNIX_PLACEHOLDER,
    }


# The keys each manage flag adds to the operator's own digest.
_CLAUDE_KEYS = {"authelia_claude_password_argon2", "authelia_claude_totp_secret"}
_AGENT_KEYS = {
    "authelia_agent_password_argon2",
    "authelia_claude_unix_password_argon2",
}
_USER_KEYS = {"authelia_password_argon2"} | _CLAUDE_KEYS | _AGENT_KEYS


@pytest.mark.parametrize(
    ("manage_claude", "manage_agent"),
    [(True, True), (False, True), (True, False), (False, False)],
)
def test_the_placeholder_render_places_a_managed_users_digest_only(
    manage_claude, manage_agent
):
    """`secret.py set` checks a digest only when the placeholder render places it.

    A cluster that manages no claude user must not need its digest or its TOTP secret.
    """
    flags = {
        "authelia_k8s_manage_claude_user": manage_claude,
        "authelia_k8s_manage_agent_user": manage_agent,
    }
    text = render_role_template(
        "authelia",
        "config-secret.yaml",
        {**placeholder_vars(_USER_KEYS), **flags},
    )
    unplaced = (set() if manage_claude else _CLAUDE_KEYS) | (
        set() if manage_agent else _AGENT_KEYS
    )
    placed = Sentinels(_USER_KEYS).key_set({"config-secret.yaml": text})
    assert placed == _USER_KEYS - unplaced


def _seed_container() -> dict:
    (seed,) = [
        c for c in pod_spec()["initContainers"] if c["name"] == "seed-claude-totp"
    ]
    return seed


def test_the_seed_init_container_reads_the_key_the_secret_renders():
    """The init container replaced an exec into the running pod, so it must find its input.

    A `secretKeyRef` naming a key the Secret does not carry leaves the pod in
    CreateContainerConfigError, which under Recreate is an SSO outage.
    """
    seed = _seed_container()
    refs = [
        e["valueFrom"]["secretKeyRef"]
        for e in seed["env"]
        if "secretKeyRef" in e.get("valueFrom", {})
    ]
    assert refs == [{"name": "authelia-config", "key": "claude-totp-secret"}], refs
    secret = authelia_doc("Secret", "authelia-config")
    assert "claude-totp-secret" in secret["stringData"], sorted(secret["stringData"])


def test_the_seed_migrates_first_and_keeps_the_otpauth_uri_out_of_the_log():
    """`totp generate` refuses an outdated schema, and it prints the secret on stdout."""
    seed = _seed_container()
    script = seed["command"][-1]
    migrate = script.index("authelia storage migrate up")
    generate = script.index("authelia storage user totp generate")
    assert migrate < generate, script
    assert "schema already up to date" in script[migrate:generate], script
    after = script[generate:]
    assert ">/dev/null" in after[: after.index("then")], script
