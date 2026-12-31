"""Authelia's `qui` client admits the operator alone.

qui holds one user account, so any Authelia user it admitted would act as the operator.
"""

from _authelia_render import config


def test_qui_client_admits_the_operator_alone():
    oidc = config()["identity_providers"]["oidc"]
    (client,) = [c for c in oidc["clients"] if c["client_id"] == "qui"]
    policy = oidc["authorization_policies"][client["authorization_policy"]]
    assert policy["default_policy"] == "deny"
    [rule] = policy["rules"]
    assert rule["subject"].startswith("user:")
