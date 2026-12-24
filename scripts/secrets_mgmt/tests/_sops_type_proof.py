"""The fixture tree for CI's `sops-manifest-type-proof` job.

A secret that no substitution can carry ships as a `.sops.bin` file, and a `secretGenerator`
makes one field of a Secret from it. Nothing offline shows what kustomize-controller and the
API server do with such a file. The job measures it in a throwaway kind cluster, and this module
builds what the job applies:

- `artifact/green/` is a tag's directory as `attach_secret_files` writes it, over files
  `secret.py`'s `encrypt_value` wrote. Its values are `0123`, a 16-digit value above 2**53,
  which a float64 detour would change, and a block of several lines.
- `artifact/red/` is the same directory with one field renamed to end in `.json`.
  kustomize-controller takes a generator file's format from the field's name, so the job
  requires this half to fail, or that value to come back changed. The renderer refuses such a
  field name, and this half shows why.
- `expected/<field>` holds each value, which the job compares byte for byte.
- `flux-objects.yaml` holds one OCIRepository and a Kustomization with `decryption` for each
  half, on separate paths of one artifact, so red's failure cannot block green's apply.
- `sops/keys/cluster.txt` is the age key the job loads into the `sops-age` Secret.

Every key is generated per run by `_cluster_vars_fixture.make_sops_tree`. Nothing here reads
the real `secrets/`.

Run (the job's form): PYTHONPATH=scripts:scripts/secrets_mgmt/tests \
    uv run python scripts/secrets_mgmt/tests/_sops_type_proof.py --out DIR --registry HOST:PORT
"""

import argparse
import shutil
import sys
from pathlib import Path

import yaml

from _cluster_vars_fixture import make_sops_tree
from lib import secret_store
from renderer.renderer_lib.bundle import KUSTOMIZATION, kustomization_text
from renderer.renderer_lib.cluster import RenderedTag
from renderer.renderer_lib.placeholders import sentinel
from renderer.renderer_lib.sops_entries import attach_secret_files
from secrets_mgmt.secret import encrypt_value

NAMESPACE = "proof"

# 2**53 + 1 is the smallest integer a float64 cannot hold, so a JSON number detour turns it into
# ...992.
VALUES = {
    "zero_lead": "0123",
    "long_digits": "9007199254740993",
    "block": "-----FIXTURE BLOCK-----\nline \\n two\n-----END FIXTURE-----\n",
}
# The field the red half renames.
MISREAD = "long_digits"


def _entry() -> str:
    """The sentinel render of a role's `render_sops_manifests` entry holding every value."""
    return yaml.safe_dump(
        {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": {"name": "proof-green", "namespace": NAMESPACE},
            "type": "Opaque",
            "stringData": {field: sentinel(f"proof_{field}") for field in VALUES},
        }
    )


def flux_objects(registry: str) -> str:
    """The OCIRepository and the two Kustomizations, as one multi-document YAML."""
    docs = [
        {
            "apiVersion": "source.toolkit.fluxcd.io/v1",
            "kind": "OCIRepository",
            "metadata": {"name": "proof", "namespace": "flux-system"},
            "spec": {
                "interval": "1m",
                "url": f"oci://{registry}/proof",
                "insecure": True,
                "ref": {"tag": "proof"},
            },
        }
    ]
    for half in ("green", "red"):
        docs.append(
            {
                "apiVersion": "kustomize.toolkit.fluxcd.io/v1",
                "kind": "Kustomization",
                "metadata": {"name": f"proof-{half}", "namespace": "flux-system"},
                "spec": {
                    "interval": "1m",
                    "retryInterval": "15s",
                    "timeout": "1m",
                    "prune": False,
                    "path": f"./{half}",
                    "sourceRef": {"kind": "OCIRepository", "name": "proof"},
                    "decryption": {
                        "provider": "sops",
                        "secretRef": {"name": "sops-age"},
                    },
                },
            }
        )
    return yaml.safe_dump_all(docs, sort_keys=False)


def build(out: Path, registry: str) -> None:
    """Write the fixture tree under `out`."""
    fixture = make_sops_tree(out / "sops")
    secrets_dir = fixture.tree.secrets_dir
    (secrets_dir / secret_store.VALUES_NAME).mkdir()
    (out / "expected").mkdir()
    for field, value in VALUES.items():
        name = f"proof_{field}"
        text = encrypt_value(name, value, True, {fixture.cluster}, fixture.run)
        secret_store.whole_file(name, secrets_dir).write_text(text)
        (out / "expected" / field).write_text(value)

    bare = RenderedTag("green", {KUSTOMIZATION: kustomization_text([])})
    entries: dict[str, dict[str, str | None]] = {"green": {"secret.yaml": _entry()}}
    [green] = attach_secret_files([bare], entries, ["green"], secrets_dir)
    index = green.files[KUSTOMIZATION]
    renamed = index.replace(f"{MISREAD}=", f"{MISREAD}.json=")
    halves = {"green": index, "red": renamed.replace("proof-green", "proof-red")}
    for half, kustomization in halves.items():
        directory = out / "artifact" / half
        directory.mkdir(parents=True)
        for name, text in {**green.files, KUSTOMIZATION: kustomization}.items():
            (directory / name).write_text(text)
    (out / "flux-objects.yaml").write_text(flux_objects(registry))
    shutil.copy(out / "sops" / "keys" / "cluster.txt", out / "age.agekey")
    print(f"built {out}: fields {', '.join(VALUES)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument("--out", type=Path, required=True, help="an absent directory")
    parser.add_argument(
        "--registry", required=True, help="HOST:PORT source-controller pulls from"
    )
    args = parser.parse_args(argv)
    build(args.out, args.registry)
    return 0


if __name__ == "__main__":
    sys.exit(main())
