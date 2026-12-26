"""configarr's gate Job for Flux: a re-run changes nothing, and the render passes the census.

`flux_cronjob_gates` in this role's defaults opts the CronJob into a gate Job that the
renderer copies into `configarr-verify`. Flux owns configarr
since its flip, so the render tests render the real role as a flux-owned tag.

configarr's gate is a post-apply mutation, and its `homelab/rerun-safe` annotation names
`test_a_second_sync_reports_no_change`. configarr overwrites each value it manages with the one
its config names, so that test reads the config the role renders and fails on the shapes that
would make a second run write something new (`nonconvergent`). The live evidence, three
consecutive runs on 2026-10-17 and 2026-10-18 that each reported nothing created or updated,
is quoted in the PR that added this module rather than frozen here.

Run: uv run pytest k8s/roles/configarr/tests/test_configarr_gate.py
"""

import json
import re

import pytest

from lib import yaml_fast
from lib.exit_codes import RENDER_OK
from lib.json_types import as_object, as_object_list
from lib.k8s_roles import K8S_ROLES
from renderer import homelab_render
from renderer.renderer_lib.cronjob_gate import GATE_INFIX, MAX_NAME, RERUN_SAFE
from renderer.renderer_lib.ordering import Ordering
from renderer.tests._job_census import load, problems

TAG = "configarr"
VERIFY = f"{TAG}-verify"

# A full commit SHA: a branch or tag can move between gate runs.
_PINNED = re.compile(r"[0-9a-f]{40}")


def nonconvergent(config: dict) -> list[str]:
    """Why a second configarr sync with `config` would write something the first did not.

    configarr overwrites each value it manages with the one its config names, so a second run
    is a no-op unless two entries write the same value differently, or the templates move under
    it. That leaves three shapes:

    - two `customFormatDefinitions` with the same `trash_id` or `name`, which configarr writes
      in turn onto one custom format;
    - one custom format scored twice in one profile of one instance, with different scores;
    - `recyclarrRevision` not pinned to a commit.

    Args:
        config: The parsed `config.yml` the `configarr-config` Secret carries.

    Returns:
        One line per problem, empty when a second run converges.
    """
    found = []
    for key in ("trash_id", "name"):
        values = [d.get(key) for d in config.get("customFormatDefinitions") or []]
        found += [
            f"customFormatDefinitions {key} {v!r} is defined twice"
            for v in sorted({v for v in values if values.count(v) > 1})
        ]
    for arr in ("sonarr", "radarr"):
        for instance, body in (config.get(arr) or {}).items():
            scores: dict[tuple[str, str], set] = {}
            for entry in body.get("custom_formats") or []:
                for trash_id in entry.get("trash_ids") or []:
                    for target in entry.get("assign_scores_to") or []:
                        key = (trash_id, target.get("name"))
                        scores.setdefault(key, set()).add(target.get("score"))
            found += [
                f"{arr}/{instance}: {tid} is scored {sorted(s, key=str)} in {profile}"
                for (tid, profile), s in sorted(scores.items())
                if len(s) > 1
            ]
    if not _PINNED.fullmatch(str(config.get("recyclarrRevision", ""))):
        found.append("recyclarrRevision is not pinned to a commit")
    return found


def _config(out) -> dict:
    """The `config.yml` of the rendered `configarr-config` Secret."""
    secrets: list[dict] = [
        as_object(d, "config-secret.yaml")
        for d in yaml_fast.safe_load_all(
            (out / "cluster" / TAG / "config-secret.yaml").read_text()
        )
        if d
    ]
    [secret] = secrets
    return as_object(
        yaml_fast.safe_load(secret["stringData"]["config.yml"]), "config.yml"
    )


@pytest.fixture(scope="module")
def rendered(tmp_path_factory):
    """The bundle configarr renders as a flux-owned tag."""
    tmp_path = tmp_path_factory.mktemp("configarr-gate")
    out = tmp_path / "out"
    code = homelab_render.cluster(
        out,
        [TAG],
        None,
        ordering=Ordering,
        vendored=K8S_ROLES,
    )
    assert code == RENDER_OK
    return out


def _gate(out, cronjob: str) -> dict:
    [job] = [
        as_object(d, f"{cronjob}-deploy-gate.yaml")
        for d in yaml_fast.safe_load_all(
            (out / "cluster" / VERIFY / f"{cronjob}-deploy-gate.yaml").read_text()
        )
        if d
    ]
    return job


def _sync_rule_job_names() -> set[str]:
    """The Job-name patterns the configarr alert rules select a sync run by."""
    text = (
        K8S_ROLES / "observability" / "files" / "rules" / "pod-producers.yaml"
    ).read_text()
    rule_file: dict = as_object(yaml_fast.safe_load(text), "pod-producers.yaml")
    [group] = rule_file["groups"]
    return {
        pattern
        for rule in group["rules"]
        if rule.get("alert", "").startswith("ConfigarrSync")
        for pattern in re.findall(r'job_name=~"([^"]+)"', rule["expr"])
    }


def test_the_reconcile_gate_is_a_rerun_safe_mutation_the_sync_rules_count(rendered):
    # fact: k8s/roles/configarr/CLAUDE.md#How the role runs: a nightly CronJob, a gate Job per revision, and the alert rules that judge the sync
    job = _gate(rendered, "configarr")
    assert job["metadata"]["name"].startswith(f"configarr{GATE_INFIX}")
    assert job["metadata"]["annotations"] == {
        "homelab/job-kind": "mutation",
        RERUN_SAFE: "k8s/roles/configarr/tests/test_configarr_gate.py"
        "::test_a_second_sync_reports_no_change",
    }
    # kube-state-metrics exports no Job label, so the sync rules count a gate run by its name.
    [pattern] = _sync_rule_job_names()
    assert re.fullmatch(pattern, job["metadata"]["name"])
    assert job["metadata"]["labels"] == {"app": "configarr"}
    assert job["spec"]["template"]["metadata"]["labels"]["app"] == "configarr"
    # A sync that logs an error exits non-zero, and the Job runs it once more.
    [container] = job["spec"]["template"]["spec"]["containers"]
    assert {"name": "STOP_ON_ERROR", "value": "true"} in container["env"]
    assert job["spec"]["backoffLimit"] == 1


def test_the_reconcile_waits_for_both_arrs_to_read_ready(tmp_path):
    """The barrier the Ansible drain was: configarr applies only after sonarr and radarr do.

    configarr's gate reconciles against both *arrs over HTTP. Rendered with the live
    ordering, so the edge exists only while sonarr and radarr are flux-owned as well; Flux
    holds `configarr`, and so `configarr-verify`, until both Kustomizations read Ready, which
    under `wait: true` includes their rollouts.
    """
    out = tmp_path / "out"
    assert homelab_render.cluster(out, [TAG], None) == RENDER_OK
    manifests: list[dict] = as_object_list(
        list(yaml_fast.safe_load_all((out / "flux" / f"{TAG}.yaml").read_text())),
        f"{TAG}.yaml",
    )
    docs = {d["metadata"]["name"]: d["spec"] for d in manifests}
    assert {"name": "sonarr"} in docs[TAG]["dependsOn"]
    assert {"name": "radarr"} in docs[TAG]["dependsOn"]
    assert docs[TAG]["wait"] is True
    assert docs[VERIFY]["dependsOn"] == [{"name": TAG}]


def test_the_gate_passes_the_job_census(rendered):
    loaded = load(rendered)
    bundle = {TAG: loaded[TAG], VERIFY: loaded[VERIFY]}
    names = sorted(
        d["metadata"]["name"] for d in bundle[VERIFY] if d.get("kind") == "Job"
    )
    assert [n.rsplit("-", 1)[0] for n in names] == ["configarr-deploy-gate"]
    assert all(len(n) <= MAX_NAME for n in names)
    assert problems(bundle) == []


def test_a_second_sync_reports_no_change(rendered):
    # fact: k8s/roles/configarr/CLAUDE.md#How the role runs: a nightly CronJob, a gate Job per revision, and the alert rules that judge the sync
    config = _config(rendered)
    # Non-vacuity: the render carries the local and hand-made definitions and both instances.
    names = {d["name"] for d in config["customFormatDefinitions"]}
    assert {"Raw TV Recordings", "Anime Profile 1_1_0", "Anime Profile 2_2_49"} <= names
    assert set(config["sonarr"]) == {"series"} and set(config["radarr"]) == {"movies"}
    assert nonconvergent(config) == []


def test_every_synced_profile_rejects_the_fake_remux_groups(rendered):
    # fact: k8s/roles/configarr/CLAUDE.md#Scope: `delete_unmanaged_custom_formats` stays OFF, and Configarr manages the Anime profile's formats and shape and every Sonarr profile's sizes
    config = _config(rendered)
    scored = {
        (arr, target["name"], target["score"])
        for arr, instance in (("sonarr", "series"), ("radarr", "movies"))
        for entry in config[arr][instance].get("custom_formats") or []
        if "local-fake-remux-groups" in entry["trash_ids"]
        for target in entry["assign_scores_to"]
    }
    assert scored == {
        ("sonarr", "Anime", -10000),
        ("sonarr", "WEB-1080p", -10000),
        ("radarr", "HD Bluray + WEB", -10000),
    }


# Release names Sonarr grabbed, except the punctuation-stripped and subtitled-capture ones.
_RAW_TV = (
    "[shincaps] Chitose-kun wa Ramune Bin no Naka  - 21 (AT-X 1440x1080 MPEG2 AAC)",
    "[shincaps] Chitose-kun wa Ramune Bin no Naka  - 22 (AT-X 1440x1080 MPEG2 AAC)",
    "[shincaps] Chitose-kun wa Ramune Bin no Naka  - 23 (AT-X 1440x1080 MPEG2 AAC)",
    "[shincaps] Chitose-kun wa Ramune Bin no Naka  - 24 (AT-X 1440x1080 MPEG2 AAC)",
    "[NanakoRaws] Kusuriya no Hitorigoto S2E08 (NTV 1920x1080 x265 AAC)",
    "shincaps Chitose kun wa Ramune Bin no Naka 21 AT X 1440x1080 MPEG 2 AAC",
)
_NOT_RAW_TV = (
    "[SubsPlease] Chitose kun wa Ramune Bin no Naka  21 (1080p) [01D1B0BC]",
    "[AnoZu] Chitose Is in the Ramune Bottle S01E22 1080p CR WEB-DL AAC 2.0 H.264",
    "[Unfucked] Chitose Is in the Ramune Bottle  - S01E23 (1080p CR WEB-DL AVC AAC 2.0)"
    " [Multi-Subs]",
    "[SubsPlease] Chitose-kun wa Ramune Bin no Naka  - 24 (1080p) [9F897A82]",
    "[Erai-raws] Kusuriya no Hitorigoto 3rd Season - 09 [1080p CR WEB-DL AVC AAC]"
    "[MultiSub]",
    "[Group] Chitose-kun wa Ramune Bin no Naka - 21 (AT-X 1440x1080 HEVC AAC) [MultiSub]",
)


def test_a_raw_tv_recording_is_rejected_and_a_subtitled_release_is_not(rendered):
    # fact: k8s/roles/configarr/CLAUDE.md#Scope: `delete_unmanaged_custom_formats` stays OFF, and Configarr manages the Anime profile's formats and shape and every Sonarr profile's sizes
    config = _config(rendered)
    [definition] = [
        d
        for d in config["customFormatDefinitions"]
        if d["trash_id"] == "local-raw-tv-recordings"
    ]
    specs = definition["specifications"]
    # Both required, so Sonarr ANDs them: without that the negated one matches on its own.
    assert [s["required"] for s in specs] == [True, True]

    def matches(title: str) -> bool:
        return all(
            bool(re.search(s["fields"]["value"], title, re.IGNORECASE)) != s["negate"]
            for s in specs
        )

    assert [t for t in _RAW_TV if not matches(t)] == []
    assert [t for t in _NOT_RAW_TV if matches(t)] == []
    scored = {
        (target["name"], target["score"])
        for entry in config["sonarr"]["series"]["custom_formats"]
        if "local-raw-tv-recordings" in entry["trash_ids"]
        for target in entry["assign_scores_to"]
    }
    assert scored == {("Anime", -10000), ("WEB-1080p", -10000)}


# A group's name leads a release in brackets, or ends one after a hyphen. The bracketed Pixel
# name and every kept name are real releases; the others put a blocked group in the other place.
_BLOCKED_GROUPS = (
    "[Pixel] Isekai Shokudou | Restaurant to Another World S01 [Dual Audio 10bit BD1080p]"
    "[HEVC-x265]",
    "Isekai Shokudou S01E01 1080p BluRay x265-Pixel",
    "[EDGE] Isekai Shokudou - 01 [1080p][HEVC]",
    "Isekai Shokudou S01E01 1080p BluRay x265-EDGE",
    "[Ranger] Isekai Shokudou - 01 [1080p][HEVC]",
    "Isekai Shokudou S01E01 1080p BluRay x265-Ranger",
)
_KEPT_GROUPS = (
    "[Pixel-Fansub]_No_Game_No_Life_01_VOSTFR_ S01 [1920x1080]_[2B27EFDD].mp4",
    "[Anime-Koi] Dansai Bunri no Crime Edge  - 01 [h264-720p][DC257A3D].mkv",
    "[Anime Land] The Shadow's Edge (2025) (BDRip 1080p HEVC HDR10 EAC3 Atmos) CHINESE"
    " [3746D529].mkv",
    "[SubsPlease] Chitose-kun wa Ramune Bin no Naka  - 24 (1080p) [9F897A82]",
)


def test_a_blocked_group_is_caught_in_both_spellings_and_a_title_word_is_not(rendered):
    [definition] = [
        d
        for d in _config(rendered)["customFormatDefinitions"]
        if d["trash_id"] == "local-anime-profile-2_2_40"
    ]
    [spec] = definition["specifications"]
    pattern = re.compile(spec["fields"]["value"], re.IGNORECASE)
    assert [t for t in _BLOCKED_GROUPS if not pattern.search(t)] == []
    assert [t for t in _KEPT_GROUPS if pattern.search(t)] == []


def test_sonarr_sizes_come_from_the_series_preset_and_anime_from_the_anime_preset(
    rendered,
):
    # fact: k8s/roles/configarr/CLAUDE.md#Scope: `delete_unmanaged_custom_formats` stays OFF, and Configarr manages the Anime profile's formats and shape and every Sonarr profile's sizes
    series = _config(rendered)["sonarr"]["series"]
    assert series["quality_definition"] == {"type": "series"}
    profiles = series.get("quality_profiles") or []
    assert {p["name"]: p.get("quality_definition") for p in profiles} == {
        "Anime": {"type": "anime"}
    }
    assert not any("quality_sizes" in profile for profile in profiles)


def _item_name(item: dict) -> str:
    """A Sonarr profile item's name: a group's own, or its quality's."""
    return item.get("name") or item["quality"]["name"]


def _config_qualities(items: list[dict]) -> list[dict]:
    """The `qualities` list that configarr maps onto Sonarr's API `items`.

    configarr lists qualities highest priority first, the reverse of the API, and reverses each
    group's members the same way.
    """
    out = []
    for item in reversed(items):
        entry: dict = {"name": _item_name(item)}
        if item.get("items"):
            entry["qualities"] = [_item_name(i) for i in reversed(item["items"])]
        if not item["allowed"]:
            entry["enabled"] = False
        out.append(entry)
    return out


def test_the_anime_entry_restates_the_baseline_profile(rendered):
    # fact: k8s/roles/configarr/CLAUDE.md#Scope: `delete_unmanaged_custom_formats` stays OFF, and Configarr manages the Anime profile's formats and shape and every Sonarr profile's sizes
    config = _config(rendered)
    [anime] = [
        p
        for p in config["sonarr"]["series"]["quality_profiles"]
        if p["name"] == "Anime"
    ]
    path = K8S_ROLES / TAG / "files" / "baseline" / "anime-profile.json"
    baseline: dict = as_object(json.loads(path.read_text()), path.name)
    items: list[dict] = baseline["items"]
    assert anime["qualities"] == _config_qualities(items)
    cutoff_names = {
        item.get("id") or item["quality"]["id"]: _item_name(item) for item in items
    }
    assert anime["upgrade"] == {
        "allowed": baseline["upgradeAllowed"],
        "until_quality": cutoff_names[baseline["cutoff"]],
        "until_score": baseline["cutoffFormatScore"],
    }
    assert anime["min_format_score"] == baseline["minFormatScore"]
    # A score the config does not name must survive every sync.
    assert anime["reset_unmatched_scores"] == {"enabled": False}
    names = {d["trash_id"]: d["name"] for d in config["customFormatDefinitions"]}
    scored = {
        names[trash_id]: target["score"]
        for entry in config["sonarr"]["series"]["custom_formats"]
        for trash_id in entry["trash_ids"]
        for target in entry["assign_scores_to"]
        if target["name"] == "Anime"
    }
    assert scored == {
        f["name"]: f["score"]
        for f in baseline["formatItems"]
        if f["score"] or f["name"].startswith("Anime Profile ")
    }


def test_a_custom_format_defined_twice_is_flagged(rendered):
    config = _config(rendered)
    config["customFormatDefinitions"].append(dict(config["customFormatDefinitions"][0]))
    assert nonconvergent(config) == [
        "customFormatDefinitions trash_id 'local-fake-remux-groups' is defined twice",
        "customFormatDefinitions name 'Fake/Mislabeled Remux Groups' is defined twice",
    ]


def test_a_custom_format_scored_twice_in_one_profile_is_flagged(rendered):
    config = _config(rendered)
    config["sonarr"]["series"]["custom_formats"].append(
        {
            "trash_ids": ["local-anime-trusted-groups"],
            "assign_scores_to": [{"name": "Anime", "score": 50}],
        }
    )
    assert nonconvergent(config) == [
        "sonarr/series: local-anime-trusted-groups is scored [200, 50] in Anime"
    ]


def test_a_template_revision_on_a_branch_is_flagged(rendered):
    config = _config(rendered)
    config["recyclarrRevision"] = "master"
    assert nonconvergent(config) == ["recyclarrRevision is not pinned to a commit"]
