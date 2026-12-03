"""Guard: Airflow's base tag, its `apache-airflow` pin and its constraints URL name one version.

Renovate moves the three in one PR (the airflow packageRule in renovate.json), but the base tag
comes from the dockerfile manager and the other two from a regex manager over PyPI, so a PR can
arrive with one ahead of the others. pip then installs a core the base image does not carry, or
resolves the providers against another release's constraints.

Run: uv run pytest tests/services/apps/test_airflow_pins.py
"""

import re

from _k8s_render import rendered_build_text


def airflow_versions(dockerfile: str) -> dict[str, str | None]:
    """The Airflow version each of the three sites names, None where the site is missing."""

    def find(pattern: str) -> str | None:
        match = re.search(pattern, dockerfile)
        return match[1] if match else None

    return {
        "base tag": find(r"FROM apache/airflow:slim-(\d+\.\d+\.\d+)-python"),
        "apache-airflow pin": find(r'"apache-airflow==(\d+\.\d+\.\d+)"'),
        "constraints URL": find(r"/constraints-(\d+\.\d+\.\d+)/"),
    }


def _disagreement(dockerfile: str) -> str | None:
    versions = airflow_versions(dockerfile)
    missing = sorted(site for site, version in versions.items() if version is None)
    if missing:
        return f"no Airflow version found at {missing}"
    if len(set(versions.values())) > 1:
        return f"the Airflow sites disagree: {versions}"
    return None


def test_the_rendered_dockerfile_names_one_airflow_version_is_clean() -> None:
    assert _disagreement(rendered_build_text("airflow")) is None


def test_a_constraints_url_behind_the_base_tag_is_flagged() -> None:
    dockerfile = rendered_build_text("airflow")
    version = airflow_versions(dockerfile)["constraints URL"]
    assert version
    stale = dockerfile.replace(f"/constraints-{version}/", "/constraints-0.0.1/")
    assert _disagreement(stale) == (
        "the Airflow sites disagree: "
        f"{{'base tag': '{version}', 'apache-airflow pin': '{version}', 'constraints URL': '0.0.1'}}"
    )
