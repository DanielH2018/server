"""An address, a host path or an image that two consumers read is defined once.

A role's defaults reach only that role's render, and a component's only its own host's, so a value
both sides need goes in `estate/vars.yml`, which every render reads. A copy on each side renders
green when one of them changes, and the two halves then disagree on a live host. An image that
two k8s roles run is pinned in `k8s/vars.yml`, so one bump moves every role that runs it.

Run: uv run pytest tests/repo/census_rows/test_shared_values_have_one_home.py
"""

import re
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path

from _helpers import REPO
from lib import yaml_fast
from lib.estate import REPO_INVENTORY
from lib.facts.pins import image_pins
from lib.json_types import as_object

# An absolute path of two or more parts, an IPv4 address or network, or `host:port`.
SHARED_SHAPE = re.compile(
    r"(?:/[^/]+){2,}/?|\d+(?:\.\d+){3}(?:/\d+)?|[\w.-]+:\d+", re.ASCII
)
# The address a URL names, so `http://<address>:<port>` cannot repeat a bare one.
URL_ADDRESS = re.compile(r"\w+://(\d+(?:\.\d+){3})", re.ASCII)
# Loopback and Cloudflare's public resolvers, which two files can name for unrelated reasons.
COMMON = frozenset({"127.0.0.1", "1.1.1.1", "1.0.0.1"})

Layers = Mapping[str, Mapping[str, object]]


def _strings(node: object) -> Iterator[str]:
    if isinstance(node, dict):
        for value in node.values():
            yield from _strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from _strings(value)
    elif isinstance(node, str):
        yield node


def values_with_two_homes(layers: Layers) -> list[str]:
    """One line for each address or path that files of two different layers define."""
    homes: dict[str, dict[str, str]] = defaultdict(dict)
    for layer, files in layers.items():
        for path, doc in files.items():
            for text in _strings(doc):
                shared = [text] if SHARED_SHAPE.fullmatch(text) else []
                for value in shared + URL_ADDRESS.findall(text):
                    if value not in COMMON:
                        homes[value].setdefault(layer, path)
    return [
        f"{value} is defined in {' and '.join(sorted(found.values()))}"
        for value, found in sorted(homes.items())
        if len(found) > 1
    ]


def images_with_two_homes(
    pins: Mapping[str, Sequence[tuple[str, str, str]]],
) -> list[str]:
    """One line for each image of `image_pins` that two files under `k8s/` pin.

    A `*_next_image` key does not count: it is one role's move to the next Postgres major.
    """
    homes: dict[str, set[str]] = defaultdict(set)
    for image, found in pins.items():
        for _, var, path in found:
            if path.startswith("k8s/") and not var.endswith("_next_image"):
                homes[image].add(path)
    return [
        f"{image} is pinned in {' and '.join(sorted(paths))}"
        for image, paths in sorted(homes.items())
        if len(paths) > 1
    ]


def _docs(paths: list[Path], key: str | None = None) -> dict[str, object]:
    """Each file's mapping, or its `key` alone, by repo path."""
    docs = {}
    for path in paths:
        name = str(path.relative_to(REPO))
        doc = as_object(yaml_fast.safe_load(path.read_text()) or {}, name)
        docs[name] = doc.get(key) if key else doc
    return docs


def _layers() -> Layers:
    hosts = REPO / "hosts"
    return {
        "shared": _docs(list(REPO_INVENTORY.shared_files())),
        "role": _docs(sorted(REPO.glob("k8s/roles/*/defaults/main.yml"))),
        "host": _docs(
            [*hosts.glob("components/*/defaults/main.yml"), *hosts.glob("*/vars.yml")]
        )
        | _docs(
            [*hosts.glob("components/*/component.yml"), *hosts.glob("*/package.yml")],
            "defaults",
        ),
    }


def test_no_address_or_path_has_two_homes_is_clean():
    assert values_with_two_homes(_layers()) == [], (
        "move the value to estate/vars.yml and read that name on both sides"
    )


def test_the_census_reads_a_file_of_each_kind():
    layers = _layers()
    assert "/srv/media" in _strings(layers["shared"])
    assert "k8s/roles/traefik/defaults/main.yml" in layers["role"]
    assert {
        "hosts/components/claude-code/defaults/main.yml",
        "hosts/components/nut-secondary/component.yml",
        "hosts/daniel-box/vars.yml",
        "hosts/daniel-box/package.yml",
    } <= set(layers["host"])


def test_a_copy_on_each_side_is_flagged():
    role = {"role.yml": {"nut_ip": "10.43.171.124", "dns": ["1.1.1.1"]}}
    host = {"host.yml": {"upsd": {"ip": "10.43.171.124"}, "dns": "1.1.1.1"}}
    assert values_with_two_homes({"role": role, "host": host}) == [
        "10.43.171.124 is defined in host.yml and role.yml"
    ]
    assert values_with_two_homes({"role": role, "host": {}}) == []
    url = {"host.yml": {"urls": ["http://10.43.171.124:3493"]}}
    assert values_with_two_homes({"role": role, "host": url}) == [
        "10.43.171.124 is defined in host.yml and role.yml"
    ]


def test_no_image_has_two_homes_is_clean():
    pins = image_pins(REPO)
    assert {"python", "traefik"} <= set(pins)
    assert images_with_two_homes(pins) == [], (
        "pin the image once in k8s/vars.yml and read that name in every role"
    )


def test_an_image_two_roles_pin_is_flagged():
    first = ("3.24", "a_k8s_init_image", "k8s/roles/a/defaults/main.yml")
    second = ("3.25", "b_k8s_init_image", "k8s/roles/b/defaults/main.yml")
    move = ("20.0", "b_k8s_postgres_next_image", "k8s/roles/b/defaults/main.yml")
    assert images_with_two_homes({"alpine": [first, second]}) == [
        "alpine is pinned in k8s/roles/a/defaults/main.yml and k8s/roles/b/defaults/main.yml"
    ]
    assert images_with_two_homes({"alpine": [first, move]}) == []
