"""observability's dashboard ConfigMaps are a render of the boards the role lists.

The role's builder (`builder_lib/grafana.py:dashboards`) writes one ConfigMap per `observability_dashboard_folders`
entry, holding the boards that entry lists, each passed through `grafana_deploy_annotated`.

- The lists must match the files. A board on disk that no list names reaches no Grafana, and a
  listed board with no file fails the render.
- Each rendered key is the filter's output for its file, so both deploy-annotation queries
  reach every board.
- Each ConfigMap is under the API server's 1 MiB object cap.

Run: uv run pytest tests/services/dashboards/test_dashboard_configmaps.py
"""

import json
from pathlib import Path

import pytest

from _helpers import load_defaults, K8S_ROLES
from _k8s_render import rendered_texts
from renderer.template_filters.grafana_dashboards import grafana_deploy_annotated
from lib import yaml_fast
from lib.estate import shared_vars
from lib.json_types import as_object

ROLE = K8S_ROLES / "observability"
DASHBOARDS_DIR = ROLE / "files" / "dashboards"
RENDERED = "grafana-dashboards.yaml"
# The API server refuses an object larger than this.
OBJECT_CAP = 1024 * 1024
# The biggest board, named so a census over the folders cannot pass empty.
LARGEST = ("Infrastructure", "docker-and-system-monitoring.json")


def list_drift(dashboards_dir: Path, listed: dict[str, list[str]]) -> list[str]:
    """One line per board on disk that no list names, and per listed board with no file."""
    on_disk = {
        (p.parent.relative_to(dashboards_dir).as_posix(), p.name)
        for p in dashboards_dir.rglob("*.json")
    }
    named = {(folder, board) for folder, boards in listed.items() for board in boards}
    return [
        f"{folder}/{board}: on disk, so add it under {folder} in observability_dashboard_folders"
        for folder, board in sorted(on_disk - named)
    ] + [
        f"{folder}/{board}: listed with no file"
        for folder, board in sorted(named - on_disk)
    ]


def _listed() -> dict[str, list[str]]:
    return load_defaults(ROLE)["observability_dashboard_folders"]


def test_every_board_on_disk_is_listed_and_every_listed_board_exists():
    assert LARGEST[1] in _listed()[LARGEST[0]]
    assert list_drift(DASHBOARDS_DIR, _listed()) == []


def test_an_unlisted_board_and_a_listed_board_with_no_file_are_flagged(tmp_path):
    (tmp_path / "Apps" / "deep").mkdir(parents=True)
    (tmp_path / "root.json").write_text("{}")
    (tmp_path / "Apps" / "deep" / "nested.json").write_text("{}")
    (tmp_path / "Apps" / "kept.json").write_text("{}")
    (tmp_path / "Apps" / "new.json").write_text("{}")
    assert list_drift(tmp_path, {"Apps": ["kept.json", "gone.json"]}) == [
        "./root.json: on disk, so add it under . in observability_dashboard_folders",
        "Apps/new.json: on disk, so add it under Apps in observability_dashboard_folders",
        "Apps/deep/nested.json: on disk, so add it under Apps/deep in observability_dashboard_folders",
        "Apps/gone.json: listed with no file",
    ]


def _configmaps(text: str) -> dict[str, dict]:
    docs: list[dict] = [
        as_object(doc, "grafana-dashboards.yaml")
        for doc in yaml_fast.safe_load_all(text)
        if doc
    ]
    return {doc["metadata"]["name"]: doc for doc in docs}


@pytest.fixture(scope="module")
def rendered() -> dict[str, dict]:
    (text,) = [
        t
        for role, name, t in rendered_texts()
        if (role, name) == ("observability", RENDERED)
    ]
    return _configmaps(text)


def test_each_folder_renders_one_configmap_holding_its_annotated_boards(rendered):
    defaults = load_defaults(ROLE)
    assert sorted(rendered) == sorted(
        f"grafana-dashboards-{f.lower()}" for f in _listed()
    )
    for folder, boards in _listed().items():
        configmap = rendered[f"grafana-dashboards-{folder.lower()}"]
        assert configmap["metadata"]["namespace"] == "observability"
        assert sorted(configmap["data"]) == sorted(boards)
        for board in boards:
            expected = grafana_deploy_annotated(
                (DASHBOARDS_DIR / folder / board).read_text(),
                shared_vars()["k8s_loki_homelab_uid"],
                defaults["observability_deploy_annotation_expr"],
                defaults["observability_flux_deploy_annotation_expr"],
            )
            assert configmap["data"][board] == expected, f"{folder}/{board}"
            names = [e["name"] for e in json.loads(expected)["annotations"]["list"]]
            assert {"Deploys", "Flux deploys"} <= set(names), f"{folder}/{board}"


def test_every_configmap_is_under_the_object_cap(rendered):
    sizes = {name: len(json.dumps(doc).encode()) for name, doc in rendered.items()}
    assert sizes["grafana-dashboards-infrastructure"] > 128 * 1024
    assert max(sizes.values()) < OBJECT_CAP, sizes
