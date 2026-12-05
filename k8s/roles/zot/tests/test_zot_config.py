"""zot's rendered retention keeps the built images' tag names longer than everyone else's.

Run: uv run pytest k8s/roles/zot/tests/test_zot_config.py
"""

import json

from _k8s_render import render_role_template
from lib import yaml_fast
from lib.json_types import as_object


def _config() -> dict:
    docs: list[dict] = [
        as_object(d, "deployment.yaml.j2")
        for d in yaml_fast.safe_load_all(
            render_role_template("zot", "deployment.yaml.j2")
        )
        if d
    ]
    (config_map,) = [d for d in docs if d["kind"] == "ConfigMap"]
    return json.loads(config_map["data"]["config.json"])


def _policy_for(repo: str, policies: list[dict]) -> dict:
    """The policy zot applies to `repo`: the first whose pattern matches (`getRepoPolicy`)."""
    for policy in policies:
        for pattern in policy["repositories"]:
            prefix = pattern.removesuffix("**")
            if repo.startswith(prefix):
                return policy
    raise AssertionError(f"no policy matches {repo}")


def _count(policy: dict) -> int:
    (count,) = [
        rule["mostRecentlyPushedCount"]
        for rule in policy["keepTags"]
        if "mostRecentlyPushedCount" in rule
    ]
    return count


def test_a_built_image_keeps_more_tag_names_than_a_third_party_one():
    # fact: k8s/roles/zot/CLAUDE.md#Notable
    policies = _config()["storage"]["retention"]["policies"]
    built = _policy_for("ghcr/danielh2018/nut", policies)
    third_party = _policy_for("ghcr/project-zot/zot", policies)
    assert _count(built) > _count(third_party)
    for policy in (built, third_party):
        assert policy["keepTags"][0] == {"patterns": ["^keep-"]}


def test_anyone_may_read_and_only_the_writer_may_write():
    # fact: k8s/roles/zot/CLAUDE.md#Notable
    http = _config()["http"]
    (rule,) = http["accessControl"]["repositories"].values()
    assert rule["anonymousPolicy"] == ["read"]
    (writer,) = rule["policies"]
    assert {"create", "update", "delete"} <= set(writer["actions"])
    assert http["auth"]["htpasswd"]["path"].startswith("/etc/zot-auth/")
