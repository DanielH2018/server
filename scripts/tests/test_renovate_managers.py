"""Guards on renovate.json's config and packageRules that Renovate's own extract cannot see.

Whether each custom manager still matches its pins is CI's job: `renovate_config.sh extract`
runs Renovate's extract and `scripts/validate/renovate_extract.py` holds it against the
expected-dependency table.
"""

import re
from pathlib import PurePosixPath

from _renovate import (
    EXPECTED_DEPS,
    _PACKAGE_RULES,
    _RENOVATE_CONFIG,
    _minimatch_to_regex,
)


def test_ignore_paths_hides_no_file_that_holds_a_pin() -> None:
    hiding = [_minimatch_to_regex(glob) for glob in _RENOVATE_CONFIG["ignorePaths"]]
    files = {d.file for d in EXPECTED_DEPS}
    assert "k8s/roles/n8n/templates/Dockerfile-runners.j2" in files
    assert [f for f in sorted(files) if any(p.match(f) for p in hiding)] == []


def test_coredns_allowed_versions_skip_the_upstream_stray_tags() -> None:
    """coredns/coredns carries stray tags `v002` ... `v011` beside its releases.

    Renovate would rank `v011` above 1.14.7 and raise a PR whose download URL 404s and whose paired
    digest stays at 1.14.7. Asserted on the pattern rather than on a version bound, because a
    bound would hide a real 2.0.0.
    """
    (rule,) = [
        r
        for r in _PACKAGE_RULES
        if r.get("matchPackageNames") == ["coredns/coredns"] and "allowedVersions" in r
    ]
    allowed = re.compile(rule["allowedVersions"].strip("/"))
    assert allowed.fullmatch("v1.14.7")
    assert allowed.fullmatch("v2.0.0")
    assert not [t for t in ("v002", "v005", "v011") if allowed.fullmatch(t)]


def test_no_k8s_role_image_is_disabled_by_a_package_rule() -> None:
    """A rule matching `currentValue: /^latest$/` once disabled every `latest@sha256:...` pin."""
    # fact: k8s/roles/texbrain/CLAUDE.md#The image comes from a fork, and why
    disabling = [r for r in _PACKAGE_RULES if r.get("enabled") is False]
    assert disabling, "no packageRule disables anything, so this reads the wrong key"
    assert not [r["description"] for r in disabling if "matchCurrentValue" in r]


def _pin_digest_rule_for(path: str) -> dict | None:
    """The packageRule that turns pinDigests on for a docker pin in `path`, if any."""
    for rule in _PACKAGE_RULES:
        if (
            rule.get("pinDigests") is True
            and "custom.regex" in rule.get("matchManagers", [])
            and "docker" in rule.get("matchDatasources", [])
            and any(
                PurePosixPath(path).full_match(g)
                for g in rule.get("matchFileNames", [])
            )
        ):
            return rule
    return None


def test_every_k8s_image_file_gets_pin_digests_from_a_package_rule() -> None:
    """The top-level `pinDigests: true` does not reach a regex-managed pin.

    Renovate's regex custom manager ships `defaultConfig = { pinDigests: false }`, and a
    manager default is merged over the repository's top-level options, so only a packageRule
    turns digest pinning back on. Without one, a tag-only pin gets no pinDigest update and a
    version bump carries no newDigest, so the manager's template never writes a digest.

    The rule must also re-slug the group: Renovate's built-in `pinDigest` config groups every
    pin into one branch, which would restart every pinned service from a single PR.
    """
    files = sorted(
        {
            d.file
            for d in EXPECTED_DEPS
            if d.manager == "regex"
            and d.datasource == "docker"
            and re.fullmatch(r"k8s/(roles/[^/]+/defaults/main|vars)\.yml", d.file)
        }
    )
    assert {"k8s/vars.yml", "k8s/roles/loki-homelab/defaults/main.yml"} <= set(files)
    uncovered = [f for f in files if _pin_digest_rule_for(f) is None]
    assert not uncovered, (
        f"no packageRule sets pinDigests for the k8s-images manager's pins in {len(uncovered)} "
        f"files (first: {uncovered[:3]}); "
        "the regex manager's own default leaves them tag-only"
    )
    rule = _pin_digest_rule_for(files[0])
    assert rule is not None
    assert rule is _PACKAGE_RULES[-1], (
        "the pinDigests rule must be the LAST packageRule: placed earlier, a 2026-10-03 dry run "
        "put every k8s image update back on one `k8s-image-depname` branch"
    )
    assert rule["groupSlug"] == "{{{groupName}}}", (
        "the pinDigests rule must slug each pin by its own group name, or Renovate's built-in "
        "pinDigest config puts every service's pin on one branch"
    )
    assert rule["group"]["commitMessageTopic"] == "{{{groupName}}}", (
        "the pinDigests rule must keep the group name in the PR title, or a denied role's pin PR "
        "loses the k8s_autodeploy: false marker the renovate_agent reads"
    )
