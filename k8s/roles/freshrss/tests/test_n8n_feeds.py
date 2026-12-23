"""The feed cache forwards the listed n8n webhooks and nothing else on n8n."""

import re

import pytest
import yaml
from _k8s_render import render_role_template

LISTED = [
    "1c6c2a3e-0000-4000-8000-00000000000a",
    "1c6c2a3e-0000-4000-8000-00000000000b",
]


def _forwards(path: str) -> bool:
    secret = yaml.safe_load(
        render_role_template(
            "freshrss", "secret-n8n-feeds.yaml", {"n8n_feed_paths": "|".join(LISTED)}
        )
    )
    conf = secret["stringData"]["n8n-feeds.conf"]
    (location,) = re.findall(r'^location ~ "(.+)" \{$', conf, re.M)
    return re.search(location, path) is not None


def test_only_the_listed_webhooks_are_forwarded():
    # fact: k8s/roles/freshrss/CLAUDE.md#Notable
    assert all(_forwards(f"/webhook/{webhook}") for webhook in LISTED)


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/signin",
        "/rest/login",
        "/webhook/",
        "/webhook/other",
        f"/webhook/{LISTED[0]}/x",
        f"/x/webhook/{LISTED[1]}",
    ],
)
def test_another_path_on_n8n_is_not_forwarded(path):
    assert not _forwards(path)
