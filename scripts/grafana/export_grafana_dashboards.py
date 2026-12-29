#!/usr/bin/env python3
"""Export the Grafana dashboards from the live DB into code.

It dumps every ``dash-db`` dashboard, preserving the live folder structure as subdirectories (the
provider has ``foldersFromFilesStructure: true``), so a fresh Grafana rebuild reproduces the same
boards in the same folders. UI edits are captured back into version control by re-running this.

    python3 scripts/grafana/export_grafana_dashboards.py

Run on daniel-box against the cluster grafana (observability/grafana — the live one
since E1); API calls exec into the pod via a privileged ``kubectl`` and build the admin auth
header in-pod from ``GF_SECURITY_ADMIN_PASSWORD``, so the password never leaves the pod
and special characters never have to survive URL/shell quoting. Idempotent; overwrites
the JSON in the role.
"""

import json
import os
import re
import subprocess
import sys
from collections.abc import Sequence

from lib.cli_help import answer_help
from lib.json_types import JsonValue, as_object, as_object_list, text_or
from renderer.template_filters.grafana_dashboards import ANNOTATION_NAME

OUTDIR = "k8s/roles/observability/files/dashboards"

# Canonical datasource uids we provision (see provisioning/datasources.yml.j2).
PROM_UID = "EGdsQqhVk"

DS_UID_REMAP = {"IH0jqv6nz": PROM_UID}

# The file name differs from the title's slug.
FILENAME_OVERRIDE = {"ddmlqvk12uozka": "traefik-custom"}


def gapi(path: str) -> JsonValue:
    """GET a Grafana API path inside the cluster grafana pod, authenticated as admin.

    Since E1 the live Grafana is the cluster one (observability/grafana); its route is
    Authelia-gated, so API calls exec into the pod instead. The admin password never
    leaves the pod: the auth header is built in-pod from GF_SECURITY_ADMIN_PASSWORD
    (the grafana-admin Secret). Run on daniel-box; `privileged` because the plain
    kubeconfig is the readonly SA, which cannot exec.
    """
    # Imported here: `lib.kubectl` raises `MissingKubectl` on import where there is no kubeconfig,
    # which broke `--help` off the cluster.
    from lib.kubectl import DEFAULT_CLUSTER, kubectl

    out = kubectl(
        DEFAULT_CLUSTER,
        "-n",
        "observability",
        "exec",
        "deploy/grafana",
        "--",
        "sh",
        "-c",
        # busybox base64 has no -w0; tr strips the wrap instead.
        'wget -qO- --header="Authorization: Basic $(printf %%s "admin:$GF_SECURITY_ADMIN_PASSWORD" | base64 | tr -d \'\\n\')" "http://localhost:3000%s"'
        % path,
        privileged=True,
        timeout=30,
    )
    return parse_reply(path, out)


def parse_reply(path: str, proc: subprocess.CompletedProcess[str]) -> JsonValue:
    """The JSON body of one `gapi` call, or a SystemExit that says what failed and what to try.

    A failed `kubectl exec` leaves stdout empty, and `json.loads("")` raised a bare
    JSONDecodeError that named neither the API path nor kubectl's own error.
    """
    if proc.returncode != 0 or not proc.stdout.strip():
        detail = (proc.stderr or "").strip().splitlines()[-1:] or ["no output"]
        raise SystemExit(
            f"GET {path} through `kubectl exec deploy/grafana` failed "
            f"(exit {proc.returncode}): {detail[0]}\n"
            "Run this on daniel-box, and check the pod with "
            "`kubectl -n observability get deploy/grafana`."
        )
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise SystemExit(
            f"GET {path} returned non-JSON ({exc.msg}): {proc.stdout[:200]!r}"
        ) from None


def slug(title: str) -> str:
    return re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", title.lower())).strip("-")


def normalize(obj: object) -> None:
    """Recursively clean a dashboard model in place.

    Three passes:

    * rewrite stale datasource uids onto the canonical ones,
    * drop the deploy annotation the render adds, so no export commits it back, and
    * drop the ephemeral ``key`` on query targets — it's a Grafana query-editor React
      key (a random UUID Grafana regenerates), not config. Keeping it adds churn and
      trips secret scanners (high-entropy string assigned to ``key``).
    """
    if isinstance(obj, dict):
        ds = obj.get("datasource")
        ds_uid = ds.get("uid") if isinstance(ds, dict) else None
        if isinstance(ds, dict) and isinstance(ds_uid, str) and ds_uid in DS_UID_REMAP:
            ds["uid"] = DS_UID_REMAP[ds_uid]
        elif isinstance(ds, str) and ds in DS_UID_REMAP:
            obj["datasource"] = DS_UID_REMAP[ds]
        annotations = obj.get("annotations")
        if isinstance(annotations, dict) and isinstance(annotations.get("list"), list):
            annotations["list"] = [
                entry
                for entry in annotations["list"]
                if not (
                    isinstance(entry, dict) and entry.get("name") == ANNOTATION_NAME
                )
            ]
        if "refId" in obj:  # this dict is a query target
            obj.pop("key", None)
        for v in obj.values():
            normalize(v)
    elif isinstance(obj, list):
        for v in obj:
            normalize(v)


def dump(d: JsonValue) -> str:
    """The one serialisation every committed dashboard is written in.

    `sort_keys` because Grafana's own export order is not stable across upgrades, and a
    hand-imported board arrives in whatever order its author saved it in; a key reorder
    on an unchanged dashboard is exactly the spurious diff the drift check must not see.
    `ensure_ascii=False` keeps a hand-authored description's em-dash as the character the
    author typed, so a re-export leaves it byte-identical.
    """
    return json.dumps(d, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main(argv: Sequence[str] = ()) -> None:
    """Export every live dashboard to a normalized JSON file under OUTDIR."""
    answer_help(__doc__, list(argv))
    index = as_object_list(gapi("/api/search?type=dash-db"), "dashboard search")
    for entry in sorted(index, key=lambda e: text_or(e["title"])):
        uid, title = text_or(entry["uid"]), text_or(entry["title"])
        folder = text_or(entry.get("folderTitle")) or "General"
        reply = as_object(gapi("/api/dashboards/uid/%s" % uid), "dashboard reply")
        d = as_object(reply["dashboard"], "dashboard")
        normalize(d)
        d["id"] = None  # let Grafana assign a local id; the stable `uid` is the key
        # DB save-counter, not config: provisioning reloads bump it and would make every later
        # drift-check dirty.
        d["version"] = 1

        name = FILENAME_OVERRIDE.get(uid, slug(title))
        subdir = "" if folder == "General" else folder
        dest_dir = os.path.join(OUTDIR, subdir)
        os.makedirs(dest_dir, exist_ok=True)
        dest = os.path.join(dest_dir, name + ".json")
        with open(dest, "w", encoding="utf-8") as fh:
            fh.write(dump(d))
        rel = os.path.relpath(dest, OUTDIR)
        print("%-38s %-30s -> %s" % (uid, title, rel))

    print("\nExported %d dashboard(s)." % len(index))


if __name__ == "__main__":
    main(sys.argv[1:])
