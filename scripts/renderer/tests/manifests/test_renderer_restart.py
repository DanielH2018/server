"""`checksum/restart`'s refusals and opt-outs, and the outside-role reference test (D3.3c).

The refusals run on fixture directories. cloudflare-ddns renders for real through
`homelab_render.cluster`. The outside-role test reads a placeholder render of every tag, so
this module carries a shard weight. pihole's and observability's stamps are in
`test_renderer_restart_fleet.py`.

Run: uv run pytest scripts/renderer/tests/manifests/test_renderer_restart.py
"""

import json

import pytest

from lib import secret_store, yaml_fast
from lib.exit_codes import RENDER_OK
from lib.json_types import as_object
from renderer.renderer_lib.documents import parse_documents
from render_share import fleet_render
from renderer import homelab_render
from lib.k8s_roles import k8s_tags
from renderer.renderer_lib.cluster import RenderedTag, RenderError
from renderer.renderer_lib.placeholders import PlaceholderRender, references, sentinel
from renderer.renderer_lib.pod_names import any_pod_template, pod_references
from renderer.renderer_lib.restart import (
    RESTART_ANNOTATION,
    opted_out,
    outside_secrets,
    restart_values,
    sops_secrets,
    stamp,
)

KEYS = ("alpha_token", "beta_token")
SOURCE = {"alpha_token": "a" * 64, "beta_token": "b" * 64}
SECRET = (
    "apiVersion: v1\nkind: Secret\nmetadata:\n  name: {name}\n"
    'stringData:\n  token: "${{{key}}}"\n'
)
DEPLOYMENT = (
    "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: {name}\nspec:\n"
    "  template:\n    spec:\n      containers:\n        - name: app\n          env:\n"
    "            - name: TOKEN\n              valueFrom:\n                secretKeyRef:\n"
    "                  name: {secret}\n                  key: token\n"
)


def _two_workloads(comment: str = "") -> dict[str, dict[str, str]]:
    """Two Deployments, each reading its own Secret, and a third reading nothing."""
    files = {
        "secret-a.yaml": comment + SECRET.format(name="a", key="alpha_token"),
        "secret-b.yaml": SECRET.format(name="b", key="beta_token"),
        "deploy-a.yaml": DEPLOYMENT.format(name="one", secret="a"),
        "deploy-b.yaml": DEPLOYMENT.format(name="two", secret="b"),
        "plain.yaml": "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: three\n"
        "spec:\n  template:\n    spec:\n      containers:\n        - name: app\n",
    }
    return {"fixture": files}


def _values(source=SOURCE, comment="", quiet=()):
    return restart_values("fixture", _two_workloads(comment), KEYS, source, quiet=quiet)


def test_the_checksum_stays_put_for_a_comment_edit():
    assert _values(comment="# a reworded comment\n") == _values()


def _embedded(name: str, text: str) -> str:
    """The value of a Deployment that reads a ConfigMap holding `text` as file `name`."""
    configmap = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "c"},
        "data": {name: text},
    }
    deployment = DEPLOYMENT.format(name="one", secret="c").replace(
        "secretKeyRef", "configMapKeyRef"
    )
    files = {"config.yaml": json.dumps(configmap), "deploy.yaml": deployment}
    return restart_values("fixture", {"f": files}, KEYS, SOURCE)["one"]


CONFIG = "port: 80\nrun: |\n  # step\n  go\n"


def test_the_checksum_stays_put_for_a_comment_edit_in_an_embedded_yaml_file():
    commented = "# why\n\nport: 80  # http\nrun: |\n  # step\n  go\n"
    assert _embedded("app.yml", commented) == _embedded("app.yml", CONFIG)


@pytest.mark.parametrize(
    "old, new",
    [
        ("port: 80", "port: 81"),
        ("port: 80", 'port: "80"'),
        ("port: 80", "port: !!str 80"),
        ("  # step", "  # another step"),
    ],
    ids=["value", "quoting", "tag", "comment-line-in-a-block-scalar"],
)
def test_the_checksum_moves_for_a_settings_edit_in_an_embedded_yaml_file(old, new):
    assert _embedded("app.yml", CONFIG.replace(old, new)) != _embedded(
        "app.yml", CONFIG
    )


@pytest.mark.parametrize(
    "name, text",
    [("app.yml", "a: [\n"), ("run.sh", "port: 80\n")],
    ids=["unparsable-yaml", "script"],
)
def test_the_checksum_moves_for_a_comment_edit_in_a_file_read_as_text(name, text):
    assert _embedded(name, "# why\n" + text) != _embedded(name, text)


def test_a_key_missing_from_source_is_flagged():
    with pytest.raises(RenderError, match="alpha_token has no file"):
        _values({"beta_token": "b" * 64})


def test_an_opt_out_that_names_no_rendered_workload_is_flagged():
    with pytest.raises(RenderError, match=r"NO_RESTART names \['four'\]"):
        _values(quiet=("four",))


def test_a_name_two_workloads_share_is_flagged():
    files = _two_workloads()["fixture"]
    files["deploy-c.yaml"] = DEPLOYMENT.format(name="one", secret="b").replace(
        "  name: one\n", "  name: one\n  namespace: other\n"
    )
    with pytest.raises(RenderError, match="one names 2 workloads"):
        restart_values("fixture", {"fixture": files}, KEYS, SOURCE)


def test_an_opted_out_workload_gets_no_value():
    assert set(_values()) == {"one", "two"}
    assert set(_values(quiet=("one",))) == {"two"}


def _builder(tmp_path, source: str):
    (tmp_path / "fixture").mkdir()
    (tmp_path / "fixture" / "builder.py").write_text(source)


def test_an_opt_out_with_a_reason_is_clean(tmp_path):
    _builder(tmp_path, 'NO_RESTART = {"waited": "it reloads in place"}\n')
    assert opted_out("fixture", tmp_path) == {"waited": "it reloads in place"}


def test_an_opt_out_without_a_reason_is_flagged(tmp_path):
    _builder(tmp_path, 'NO_RESTART = {"waited": ""}\n')
    with pytest.raises(RenderError, match="NO_RESTART names waited with no reason"):
        opted_out("fixture", tmp_path)


def test_an_outside_secret_with_no_keys_is_flagged(tmp_path):
    _builder(tmp_path, 'OUTSIDE_SECRETS = {"pihole-env": []}\n')
    with pytest.raises(RenderError, match="OUTSIDE_SECRETS pihole-env lists no keys"):
        outside_secrets("fixture", tmp_path)


def test_only_these_workloads_opt_out_of_the_restart():
    """An opt-out hides a config or Secret change from its pod, so each new one is reviewed."""
    found = {tag: set(opted_out(tag)) for tag in k8s_tags()}
    assert {tag: names for tag, names in found.items() if names} == {
        "coredns": {"coredns"},
    }


def test_a_secret_shipped_as_a_sops_manifest_hashes_its_keys_source_digest():
    files = {"deploy.yaml": DEPLOYMENT.format(name="one", secret="sealed")}
    # The entry is the sentinel render `PlaceholderRender.sops_manifests` holds.
    sops = {
        "sealed.yaml": SECRET.format(name="sealed", key="x").replace(
            "${x}", sentinel("alpha_token")
        )
    }

    def value(source):
        return restart_values("fixture", {"f": files}, KEYS, source, sops)

    assert value(SOURCE) != value({**SOURCE, "alpha_token": "c" * 64})


def test_an_outside_secret_no_workload_reads_is_flagged():
    files = {"deploy.yaml": DEPLOYMENT.format(name="one", secret="pihole-env")}
    outside = {"pihole-env": ["alpha_token"], "gone": ["x"]}
    with pytest.raises(RenderError, match="no restarted workload reads"):
        restart_values("fixture", {"f": files}, KEYS, SOURCE, outside=outside)


def test_stamp_of_a_flow_style_template_is_flagged():
    text = "kind: Deployment\nmetadata:\n  name: one\nspec:\n  template: {spec: {}}\n"
    with pytest.raises(RenderError, match="not block style"):
        stamp(text, {"one": "f" * 64}, "fixture")


def _annotations(out, tag: str) -> dict[str, str | None]:
    """Each rendered workload of `tag` mapped to its `checksum/restart`, or None."""
    found = {}
    for path in sorted((out / "cluster" / tag).glob("*.yaml")):
        for obj, _ in parse_documents([path.read_text()]):
            template = any_pod_template(obj)
            if template is not None:
                annotations = (template.get("metadata") or {}).get("annotations") or {}
                found[obj.name] = annotations.get(RESTART_ANNOTATION)
    assert found, f"{tag} rendered no workload"
    return found


def test_a_workload_that_reads_its_own_renders_secret_carries_a_restart_value(tmp_path):
    assert homelab_render.cluster(tmp_path, ["cloudflare-ddns"]) == RENDER_OK
    found = _annotations(tmp_path, "cloudflare-ddns")
    assert set(found) == {"cloudflare-ddns"}
    assert all(found.values())


# A reference a flux-owned pod may make to an object its own role does not render, as
# (tag, kind, name), each with its reason. `checksum/restart` cannot see such an object, so a
# change to it rolls nothing; an entry here accepts that for its pod.
OUTSIDE_ROLE_EXEMPT: dict[tuple[str, str, str], str] = {
    ("traefik", "ConfigMap", "kube-root-ca.crt"): (
        "D5. The traefik container's projected token volume reads the cluster CA from the "
        "ConfigMap the API server publishes in every namespace. No role renders it, and its "
        "ca.crt changes only when the cluster CA is rotated, which is a rebuild."
    ),
    ("coredns", "ConfigMap", "coredns-custom"): (
        "H1.4. An optional volume from k3s's manifest. No role renders it, none exists live "
        "(measured 2026-10-22), and the Corefile imports nothing from it, so a change to it "
        "needs no pod roll."
    ),
    ("node-exporter", "ConfigMap", "nut-ghcr-mirror-probe"): (
        "#5542. The ghcr-mirror-pull sidecar GETs nut's manifest through each node's ghcr.io "
        "mirror, and only nut's render sees nut's content tag, so nut renders it. The volume "
        "is a whole-directory optional mount the sidecar re-reads on every write, so a new tag "
        "needs no pod roll."
    ),
    **{
        ("prowlarr", "Secret", f"{app}-exportarr"): (
            f"#9564. The prowlarr-app-keys seed CronJob reads {app}'s API key from the Secret "
            f"{app}'s render applies, and `flux_verify_after` orders its gate Job after {app}. "
            "The jobTemplate embeds the digest of the key's ciphertext "
            "(`APP_KEYS_DIGEST8`), so a rotation renames the gate Job and Flux runs it again "
            "with no pod roll."
        )
        for app in ("lidarr", "radarr", "sonarr")
    },
}


def outside_references(
    render, tags, exempt=OUTSIDE_ROLE_EXEMPT
) -> list[tuple[str, str, str]]:
    """Each `(tag, kind, name)` a pod of `tags` names and its own render does not hold.

    A pod holds only what its own render puts in the pod's namespace, as `restart_values`
    reads it. A Secret the tag ships as a SOPS manifest counts as its own, and so does one its
    `OUTSIDE_SECRETS` declares, whose keys `checksum/restart` hashes.
    """
    found = []
    forms = {t.tag: t for t in render.tags}
    for tag in sorted(tags):
        objs = [
            obj
            for obj, _ in parse_documents(
                text
                for files in forms[tag].directories().values()
                for text in files.values()
            )
        ]
        sops = (render.sops_manifests.get(tag) or {}).values()
        own = {(obj.kind, obj.namespace, obj.name) for obj in objs}
        by_name = {
            ("Secret", obj.name)
            for obj, _ in parse_documents(text or "" for text in sops)
            if obj.kind == "Secret"
        }
        by_name |= {("Secret", name) for name in outside_secrets(tag)}
        for obj in objs:
            template = any_pod_template(obj)
            for kind, name in sorted(pod_references(template or {})):
                held = (kind, obj.namespace, name) in own or (kind, name) in by_name
                if not held and (tag, kind, name) not in exempt:
                    found.append((tag, kind, name))
    return found


@pytest.fixture(scope="module")
def fleet():
    return fleet_render()


def test_no_flux_owned_pod_names_another_roles_secret_or_config_map_is_clean(fleet):
    assert outside_references(fleet, k8s_tags()) == []


def test_every_outside_role_exemption_is_still_a_live_flux_owned_reference(fleet):
    """An entry whose tag left Flux, or whose pod stopped naming the object, is stale."""
    found = set(outside_references(fleet, k8s_tags(), exempt={}))
    assert set(OUTSIDE_ROLE_EXEMPT) <= found, sorted(set(OUTSIDE_ROLE_EXEMPT) - found)


def test_every_outside_secret_declares_the_keys_its_owning_role_renders(fleet):
    """A declared key list that drifts from the Secret's own placeholders hashes the wrong keys.

    pihole-exporter is the named member: it reads `pihole_password` from pihole's `pihole-env`.
    """
    secrets = {
        as_object(obj.get("metadata") or {}, "metadata").get("name"): (
            t.tag,
            set(references(text)),
        )
        for t in fleet.tags
        for text in t.files.values()
        for obj in yaml_fast.safe_load_all(text)
        if isinstance(obj, dict) and obj.get("kind") == "Secret"
    }
    for tag, sops in fleet.sops_manifests.items():
        for name, keys in sops_secrets(sops, secret_store.names()).items():
            secrets[name] = (tag, keys)
    declared = {
        (tag, name): set(keys)
        for tag in k8s_tags()
        for name, keys in outside_secrets(tag).items()
    }
    assert declared[("pihole-exporter", "pihole-env")] == {"pihole_password"}
    for (tag, name), keys in declared.items():
        owner, held = secrets[name]
        assert owner != tag, f"{tag} renders {name} itself"
        assert keys == held, (
            f"{tag} declares {sorted(keys)} for {name}, which holds {held}"
        )


def test_a_flux_owned_role_whose_pod_names_another_roles_secret_is_flagged():
    files: dict[str, str] = {
        "deploy.yaml": DEPLOYMENT.format(name="one", secret="peanut-secrets")
    }
    render = PlaceholderRender([RenderedTag("fixture", files)], {}, {})
    assert outside_references(render, {"fixture"}) == [
        ("fixture", "Secret", "peanut-secrets")
    ]


def test_a_pod_that_names_a_secret_its_render_holds_in_another_namespace_is_flagged():
    elsewhere = SECRET.format(name="a", key="alpha_token").replace(
        "  name: a\n", "  name: a\n  namespace: other\n"
    )
    files: dict[str, str] = {
        "a.yaml": elsewhere,
        "deploy.yaml": DEPLOYMENT.format(name="one", secret="a"),
    }
    render = PlaceholderRender([RenderedTag("fixture", files)], {}, {})
    assert outside_references(render, {"fixture"}) == [("fixture", "Secret", "a")]
