"""zot's rendered retention, access rules and tagger timing.

Run: uv run pytest k8s/roles/zot/tests/test_zot_config.py
"""

import json
from collections import Counter

import zot_tagger
from _k8s_render import render_role_template, rendered_docs
from lib import prom_duration, yaml_fast
from lib.json_types import as_object


def _config() -> dict:
    docs: list[dict] = [
        as_object(d, "deployment.yaml.j2")
        for d in yaml_fast.safe_load_all(render_role_template("zot", "deployment.yaml"))
        if d
    ]
    (config_map,) = [d for d in docs if d["kind"] == "ConfigMap"]
    return json.loads(config_map["data"]["config.json"])


def test_every_repository_keeps_the_held_tags_and_the_four_newest_versions():
    # fact: k8s/roles/zot/CLAUDE.md#Notable
    (policy,) = _config()["storage"]["retention"]["policies"]
    assert policy["repositories"] == ["**"]
    newest = {"mostRecentlyPushedCount": 4}
    # zot files a tag under the first rule it matches, so the `keep-` rule comes first.
    assert policy["keepTags"] == [{"patterns": ["^keep-"]}, newest]
    assert policy["deleteUntagged"] is True
    assert policy["keepUntagged"] == newest


def test_anyone_may_read_and_only_the_writer_may_write():
    # fact: k8s/roles/zot/CLAUDE.md#Notable
    http = _config()["http"]
    (rule,) = http["accessControl"]["repositories"].values()
    assert rule["anonymousPolicy"] == ["read"]
    (writer,) = rule["policies"]
    assert {"create", "update", "delete"} <= set(writer["actions"])
    assert http["auth"]["htpasswd"]["path"].startswith("/etc/zot-auth/")


def _tagger_env(cronjob: dict) -> dict[str, str]:
    (container,) = cronjob["spec"]["jobTemplate"]["spec"]["template"]["spec"][
        "containers"
    ]
    return {e["name"]: e["value"] for e in container["env"] if "value" in e}


def test_a_new_pin_outlives_its_wait_for_a_keep_tag_when_every_image_changes_at_once():
    # fact: docs/adr/0048-zot-replaces-the-registry-3-mirrors-and-registry-gc.md#Consequences
    docs = [doc for _, _, doc in rendered_docs()]
    (cronjob,) = [
        d
        for d in docs
        if d["kind"] == "CronJob" and d["metadata"]["name"] == "zot-tagger"
    ]
    minute, *rest = cronjob["spec"]["schedule"].split()
    assert minute.startswith("*/") and rest == ["*"] * 4
    period = int(minute.removeprefix("*/")) * 60
    deadline = cronjob["spec"]["jobTemplate"]["spec"]["activeDeadlineSeconds"]
    env = _tagger_env(cronjob)
    upstreams = json.loads(env["ZOT_UPSTREAMS"])
    new_per_run = int(env["ZOT_NEW_PER_RUN"])
    refs = {
        ref
        for image in zot_tagger.images(docs)
        if (ref := zot_tagger.parse_ref(image, upstreams))
    }
    per_upstream = Counter(ref.repo.partition("/")[0] for ref in refs)
    assert set(per_upstream) == set(upstreams.values())
    delay = prom_duration.seconds(_config()["storage"]["retention"]["delay"])
    assert delay is not None
    # The last ref of a burst is tagged in its upstream's ceil(n / new_per_run)-th run.
    runs = max(-(-n // new_per_run) for n in per_upstream.values())
    assert delay > runs * period + deadline
