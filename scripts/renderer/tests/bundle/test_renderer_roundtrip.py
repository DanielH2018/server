"""`shadow_diff.py roundtrip` and `fluxprobe`, driven through a fake `flux` on PATH.

The fake builds a directory by re-serialising its resources and, when the Kustomization
carries `postBuild.substitute`, by a minimal substitution of `$$` and `${name}`. For the flux
probe's resolver corpus it replays what the pinned CLI v2.9.6 returned, `MEASURED`. It covers
the comparison, the reporting and the refusals, and proves nothing about Flux: CI's
`flux_roundtrip` job runs both subcommands against the pinned CLI.

Most of the module's time is the real renderer, so each tag set renders once per module
through `_render_sides`.

Run: uv run pytest scripts/renderer/tests/bundle/test_renderer_roundtrip.py
"""

import copy
import dataclasses
import json
import subprocess
import sys

import pytest

from lib import secret_store
from lib.proc_testing import fake_bin
from renderer import shadow_diff
from renderer.template_filters.secret_stubs import stub_vars
from renderer.renderer_lib.cluster import RenderedTag, render_tag
from renderer.renderer_lib.flux_probe import RESOLVER_CORPUS, TYPES_FIXTURE_MANIFEST
from renderer.renderer_lib.placeholders import (
    PlaceholderRender,
    render_placeholders,
)
from renderer.renderer_lib.roundtrip import compare_sides, render_sides, retyped

# The scalar the pinned CLI v2.9.6 printed for each resolver corpus value, built as a
# standalone `stringData` field; None where the build failed.
MEASURED = {
    "0123": "83",
    "true": "true",
    "yes": "true",
    "1e3": "1000",
    "null": "null",
    "0x1F": "31",
    "0o17": "15",
    "1:20": '"1:20"',
    "2001-12-14": '"2001-12-14T00:00:00Z"',
    "~": "null",
    "on": "true",
    ".inf": None,
    "": "null",
    "08": "8",
    "1.e3": "1000",
    "y": "true",
    "abc": "abc",
    "a.b-c.example": "a.b-c.example",
    "0123a": "0123a",
}

FOLDED = (
    "alpha bravo charlie delta echo foxtrot golf hotel india juliet v kilo lima mike"
)
# What the pinned CLI v2.9.6 published for each `PLACEMENT_CASES` field; None where the build
# failed.
MEASURED_PLACEMENTS = {
    "probe-placement-plain-hash": "x a",
    "probe-placement-plain-sound": "x a-b",
    "probe-placement-quoted-quote": None,
    "probe-placement-quoted-hash": "k: a #b",
    "probe-placement-fold-trailing-space": FOLDED,
    "probe-placement-fold-sound": FOLDED,
    "probe-placement-block-hash": "l1\na #b: c\nl3\n",
}

FAKE_FLUX = """#!{python}
import json, os, pathlib, re, sys, yaml
from yaml import CSafeDumper as Dumper, CSafeLoader as Loader
args = sys.argv[1:]
path = pathlib.Path(args[args.index("--path") + 1])
kfile = pathlib.Path(args[args.index("--kustomization-file") + 1])
values = (yaml.load(kfile.read_text(), Loader)["spec"].get("postBuild") or {{}}).get("substitute")
replay = json.loads(os.environ.get("FAKE_FLUX_REPLAY", "{{}}"))
placements = json.loads(os.environ.get("FAKE_FLUX_PLACEMENTS", "{{}}"))
if path.name in placements:
    if placements[path.name] is None:
        sys.exit("envsubst error: YAMLToJSON: yaml: line 2: did not find expected key")
    print("kind: ConfigMap\\ndata:\\n  value: " + json.dumps(placements[path.name]))
    sys.exit(0)
if values and "probe_n" in values and values["probe_n"] in replay:
    scalar = replay[values["probe_n"]]
    if scalar is None:
        sys.exit("envsubst error: YAMLToJSON: json: unsupported value")
    print({manifest!r}.replace('"${{probe_n}}"', scalar), end="")
    sys.exit(0)
resources = yaml.load((path / "kustomization.yaml").read_text(), Loader)["resources"]
out = []
for resource in resources:
    for doc in yaml.load_all((path / resource).read_text(), Loader):
        text = yaml.dump(doc, Dumper=Dumper, sort_keys=True, width=4096)
        meta = doc.get("metadata") or {{}}
        opted_out = "disabled" in (
            (meta.get("labels") or {{}}).get("kustomize.toolkit.fluxcd.io/substitute"),
            (meta.get("annotations") or {{}}).get("kustomize.toolkit.fluxcd.io/substitute"),
        )
        if values is not None and not opted_out:
            def sub(m):
                if m.group(0) == "$$":
                    return "$"
                if m.group(1) not in values:
                    sys.exit(f"variable not set (strict mode): {{m.group(1)}}")
                return values[m.group(1)]
            text = yaml.dump(
                yaml.load(re.sub(r"\\$\\$|\\$\\{{(\\w+)\\}}", sub, text), Loader),
                Dumper=Dumper,
                sort_keys=True,
                width=4096,
            )
        out.append(text)
print("---\\n".join(out), end="")
"""


@pytest.fixture
def flux_on_path(tmp_path, monkeypatch) -> str:
    fake = FAKE_FLUX.format(python=sys.executable, manifest=TYPES_FIXTURE_MANIFEST)
    bin_dir = fake_bin(tmp_path / "bin", flux=fake)
    monkeypatch.setenv("PATH", str(bin_dir))
    monkeypatch.setenv("FAKE_FLUX_REPLAY", json.dumps(MEASURED))
    monkeypatch.setenv("FAKE_FLUX_PLACEMENTS", json.dumps(MEASURED_PLACEMENTS))
    return str(bin_dir / "flux")


# Each render the module has made: placeholder mode per tag set, stub mode per tag and
# values. Every read is a deep copy, because a test edits a render in place.
_PLACEHOLDERS: dict[tuple, PlaceholderRender] = {}
_STUBS: dict[tuple[str, str], RenderedTag] = {}


def _placeholder_once(tags: list[str], keys: list[str]) -> PlaceholderRender:
    key = (tuple(tags), tuple(keys))
    if key not in _PLACEHOLDERS:
        _PLACEHOLDERS[key] = render_placeholders(tags, keys)
    return copy.deepcopy(_PLACEHOLDERS[key])


def _stub_once(tag: str, values: dict) -> RenderedTag:
    key = (tag, json.dumps(values, sort_keys=True, default=str))
    if key not in _STUBS:
        _STUBS[key] = render_tag(tag, values)
    return copy.deepcopy(_STUBS[key])


def _render_sides(root, tags, stubs, stub_render=_stub_once):
    """`render_sides`, reusing every render an earlier test in the module made."""
    return render_sides(
        root, tags, stubs, stub_render, placeholder_render=_placeholder_once
    )


def _main(*args):
    return shadow_diff.main([*args], render=_render_sides)


def test_roundtrip_over_equal_renders_is_clean(flux_on_path, tmp_path, capsys):
    out = tmp_path / "rt"
    assert _main("roundtrip", "--out", str(out), "--role", "configarr") == 0
    (summary,) = capsys.readouterr().out.splitlines()
    assert summary.startswith(
        "roundtrip: 1 tags, 0 deferred directories, 1 substituting,"
    )
    assert summary.endswith(" 0 differences, 0 documents in render_sops_manifests")


def test_a_substitute_value_changed_by_one_byte_is_flagged(
    flux_on_path, tmp_path, capsys
):
    out = tmp_path / "rt"
    assert (
        _main("roundtrip", "--out", str(out), "--role", "configarr", "--red-proof") == 1
    )
    printed = capsys.readouterr().out
    assert "changed by one byte" in printed
    # The proof changes configarr's first secret key in sorted order, `radarr_api_key`, which
    # only the configarr-config Secret carries.
    assert "configarr: Secret/homelab/configarr-config differs" in printed


def test_a_standalone_use_outside_the_guard_is_flagged():
    """Flux drops the quotes around `${email}` in CF_API_EMAIL, so `0123` becomes a number."""
    placeholder = _placeholder_once(["traefik"], secret_store.names())
    assert retyped(placeholder) == []
    unguarded = {d: k - {"email"} for d, k in placeholder.standalone.items()}
    (line,) = retyped(dataclasses.replace(placeholder, standalone=unguarded))
    assert line.startswith("traefik: Deployment/homelab/traefik changes 0123 for email")


def test_a_directory_with_no_secret_builds_once_while_both_renders_agree(
    flux_on_path, tmp_path
):
    def sides(root, edit):
        def stub_render(tag, values):
            rendered = _stub_once(tag, values)
            if tag == "littlelink":
                rendered.files["service.yaml"] += edit
            return rendered

        return _render_sides(
            root, ["configarr", "littlelink"], stub_vars(), stub_render
        )

    def builds(side) -> tuple[list[str], list[str]]:
        built = []

        def run(command, **kwargs):
            built.append(command[3])
            return subprocess.run(command, **kwargs)

        return built, compare_sides(side, flux_on_path, run).differences

    built, differences = builds(sides(tmp_path / "same", ""))
    assert sorted(built) == ["configarr", "configarr", "littlelink"]
    assert differences == []
    built, differences = builds(sides(tmp_path / "other", "---\nkind: ConfigMap\n"))
    assert built.count("littlelink") == 2
    assert len(differences) == 1


@pytest.mark.parametrize("extra", [[], ["--red-proof"]], ids=["green", "red-proof"])
def test_a_render_with_nothing_substituting_is_refused(
    flux_on_path, tmp_path, capsys, extra
):
    # node-exporter renders no secret reference. Without this refusal the green run exited 0 with
    # `0 substituting`, and the red run's setup error exited 1, which CI's red half accepts.
    out = tmp_path / "rt"
    assert _main("roundtrip", "--out", str(out), "--role", "node-exporter", *extra) == 2
    captured = capsys.readouterr()
    assert "no rendered directory substitutes" in captured.err
    assert "roundtrip:" not in captured.out


def test_roundtrip_without_flux_on_path_exits_2(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PATH", str(tmp_path))
    assert _main("roundtrip", "--out", str(tmp_path / "rt"), "--role", "configarr") == 2
    captured = capsys.readouterr()
    assert "reports no pass" in captured.err
    assert "roundtrip:" not in captured.out
    assert not (tmp_path / "rt").exists()


def test_fluxprobe_passes_every_case_the_measured_cli_returns(
    flux_on_path, tmp_path, capsys
):
    assert _main("fluxprobe", "--out", str(tmp_path / "probe")) == 0
    lines = capsys.readouterr().out.splitlines()
    assert not [ln for ln in lines if ln.startswith("FAIL")]
    assert sum(ln.startswith("ok resolver ") for ln in lines) == len(RESOLVER_CORPUS)
    assert sum(ln.startswith("ok placement ") for ln in lines) == len(
        MEASURED_PLACEMENTS
    )
    assert {
        "ok probe-substitute escaped-run: '$$$$$${x}' came back as '$$${x}'",
        "ok resolver '1e3': the CLI returned 1000, the resolver refuses it",
        "ok placement quoted-quote \"it's\": the CLI's build exited 1, breakages names it",
    } <= set(lines)


def test_fluxprobe_with_an_expected_output_missing_is_flagged(
    flux_on_path, tmp_path, capsys
):
    assert _main("fluxprobe", "--out", str(tmp_path / "probe"), "--red-proof") == 1
    printed = capsys.readouterr().out
    assert "FAIL probe-substitute red-proof-absent: missing from the output" in printed
    # The red proof reads FLUX_KEEPS_BUT_REFUSED as empty, so the CLI's kept `1:20` fails.
    assert "FAIL resolver '1:20': " in printed


@pytest.mark.parametrize(
    ("value", "scalar", "failure"),
    [
        # A CLI that started typing `abc` would meet a resolver that passes it.
        ("abc", "null", "so the guard would pass a value Flux retypes"),
        # A CLI that kept `yes` would meet a resolver that refuses it.
        ("yes", '"yes"', "and it is not in FLUX_KEEPS_BUT_REFUSED"),
        # A CLI that started typing `1:20` leaves FLUX_KEEPS_BUT_REFUSED naming it.
        ("1:20", "80", "so FLUX_KEEPS_BUT_REFUSED is stale"),
    ],
)
def test_fluxprobe_where_the_resolver_and_the_cli_disagree_is_flagged(
    flux_on_path, tmp_path, monkeypatch, capsys, value, scalar, failure
):
    monkeypatch.setenv("FAKE_FLUX_REPLAY", json.dumps({**MEASURED, value: scalar}))
    assert _main("fluxprobe", "--out", str(tmp_path / "probe")) == 1
    failed = [
        ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("FAIL")
    ]
    assert len(failed) == 1, failed
    assert failed[0].startswith(f"FAIL resolver {value!r}: ")
    assert failure in failed[0]


def test_fluxprobe_where_the_cli_stops_folding_at_80_columns_is_flagged(
    flux_on_path, tmp_path, monkeypatch, capsys
):
    unfolded = FOLDED.replace("v kilo", "v  kilo")
    monkeypatch.setenv(
        "FAKE_FLUX_PLACEMENTS",
        json.dumps(
            {**MEASURED_PLACEMENTS, "probe-placement-fold-trailing-space": unfolded}
        ),
    )
    assert _main("fluxprobe", "--out", str(tmp_path / "probe")) == 1
    failed = [
        ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("FAIL")
    ]
    assert failed == [
        "FAIL placement fold-trailing-space 'v ': the CLI publishes it whole, breakages "
        "names it, so dump_as_flux no longer models the pinned CLI"
    ]


def test_roundtrip_dropping_a_document_more_than_the_entries_is_flagged(
    flux_on_path, tmp_path
):
    def two_documents(tag, values):
        rendered = _stub_once(tag, values)
        extra = rendered.files["passphrase-secret.yaml"]
        rendered.files["passphrase-secret.yaml"] += "---\n" + extra.replace(
            "vault-mcp-passphrase", "vault-mcp-hidden"
        )
        return rendered

    sides = _render_sides(
        tmp_path / "rt",
        ["vault-mcp"],
        stub_vars(),
        stub_render=two_documents,
    )

    report = compare_sides(sides, flux_on_path)
    assert report.differences == []
    assert report.exit_code() == 1
    assert (
        "roundtrip: dropped 2 documents for 1 render_sops_manifests entries; each entry "
        "is one document"
    ) in report.lines()
