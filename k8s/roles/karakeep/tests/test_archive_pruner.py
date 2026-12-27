"""The archive pruner's rules, driven through main() against a recording fake of the REST API.

Every test runs the script end to end and asserts on the HTTP requests that reach the
transport, so the apply gate is checked where a DELETE would actually be sent.

Run: uv run pytest k8s/roles/karakeep/tests
"""

import ast
import io
import json
import urllib.parse
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

import karakeep_archive_pruner

ROLE = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 10, 12, 12, 0, tzinfo=UTC)
ARGS = [
    "--screenshot-days=30",
    "--delete-days=90",
    "--max-deletes=50",
    "--auto-tag=0-5m",
]


def bookmark(bid, age_days, assets=()):
    return {
        "id": bid,
        "title": bid,
        "archived": True,
        "favourited": False,
        "note": None,
        "modifiedAt": (NOW - timedelta(days=age_days))
        .isoformat()
        .replace("+00:00", "Z"),
        "tags": [],
        "assets": [{"id": aid, "assetType": t} for aid, t in assets],
    }


class FakeKarakeep:
    """Serves one page of archived bookmarks and no tags, and records every request."""

    def __init__(self, bookmarks, highlighted=()):
        self.bookmarks = bookmarks
        self.highlighted = set(highlighted)
        self.calls = []

    @contextmanager
    def __call__(self, req, timeout, retry_seconds):
        url = urllib.parse.urlparse(req.full_url)
        path = url.path.removeprefix("/api/v1/")
        self.calls.append((req.get_method(), path))
        body = None
        if path == "users/me":
            body = {"id": "u"}
        elif path == "bookmarks":
            assert urllib.parse.parse_qs(url.query)["archived"] == ["true"]
            body = {"bookmarks": self.bookmarks, "nextCursor": None}
        elif path == "tags":
            body = {"tags": [], "nextCursor": None}
        elif path.endswith("/highlights"):
            bid = path.split("/")[1]
            body = {"highlights": [{"id": "h"}] if bid in self.highlighted else []}
        yield io.BytesIO(json.dumps(body).encode() if body is not None else b"")

    def deletes(self):
        return [p for m, p in self.calls if m == "DELETE"]


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("KARAKEEP_API_URL", "http://karakeep:3000/api/v1")
    monkeypatch.setenv("KARAKEEP_API_KEY", "k")


def run(api, *extra):
    return karakeep_archive_pruner.main([*ARGS, *extra], opener=api, now=NOW)


def test_a_highlight_protects_a_bookmark_due_for_deletion_but_not_its_screenshot():
    b = bookmark("b", 200, assets=[("s1", "screenshot")])
    api = FakeKarakeep([b], highlighted=("b",))
    run(api, "--apply")
    assert api.deletes() == ["bookmarks/b/assets/s1"]


def test_a_dry_run_sends_no_delete():
    api = FakeKarakeep(
        [bookmark("old", 120), bookmark("mid", 40, assets=[("s1", "screenshot")])]
    )
    run(api)
    assert api.deletes() == []


class StatefulKarakeep(FakeKarakeep):
    """A FakeKarakeep whose DELETEs remove the bookmark or asset, so a second run sees the result."""

    @contextmanager
    def __call__(self, req, timeout, retry_seconds):
        with super().__call__(req, timeout, retry_seconds) as body:
            yield body
        if req.get_method() != "DELETE":
            return
        parts = self.calls[-1][1].split("/")
        if len(parts) == 2:
            self.bookmarks = [b for b in self.bookmarks if b["id"] != parts[1]]
        else:
            for b in self.bookmarks:
                if b["id"] == parts[1]:
                    b["assets"] = [a for a in b["assets"] if a["id"] != parts[3]]


def test_a_second_run_changes_nothing():
    """The rerun-safe test karakeep-verify's gate Job names (`flux_cronjob_gates`).

    Under Flux the gate copy and a scheduled firing can overlap, and the gate re-runs on every
    karakeep revision, so a run straight after an applied one must send no DELETE. A run that
    reached `--max-deletes` leaves work for the next, but that work is due whichever run takes it.
    """
    # fact: k8s/roles/karakeep/CLAUDE.md#The pruner's gate Job runs once per revision; a failed run holds it
    api = StatefulKarakeep(
        [bookmark("old", 120), bookmark("mid", 40, assets=[("s1", "screenshot")])]
    )
    run(api, "--apply")
    assert sorted(api.deletes()) == ["bookmarks/mid/assets/s1", "bookmarks/old"]
    api.calls.clear()
    run(api, "--apply")
    assert api.deletes() == []


def test_max_deletes_caps_deletions_per_run_and_reports_the_rest_once(capsys):
    api = FakeKarakeep([bookmark(f"b{i}", 100) for i in range(4)])
    karakeep_archive_pruner.main(
        ["--screenshot-days=30", "--delete-days=90", "--max-deletes=2", "--apply"],
        opener=api,
        now=NOW,
    )
    assert api.deletes() == ["bookmarks/b0", "bookmarks/b1"]
    out = capsys.readouterr().out
    assert "deferred 2 deletes to later runs: --max-deletes 2 reached" in out
    assert "b2" not in out and "b3" not in out


@pytest.mark.parametrize(
    "malform",
    [lambda b: b.pop("tags"), lambda b: b.update(archived=False)],
    ids=["no-tags", "not-archived"],
)
def test_a_bookmark_of_the_wrong_shape_aborts_before_any_change(malform):
    malformed = bookmark("b", 200)
    malform(malformed)
    api = FakeKarakeep([bookmark("ok", 200), malformed])
    with pytest.raises(SystemExit):
        run(api, "--apply")
    assert api.deletes() == []


def test_the_auto_tag_default_names_every_tag_the_time_tagger_attaches():
    tree = ast.parse((ROLE / "files" / "karakeep-time-tagger.py").read_text())
    attached = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(
            getattr(t, "id", None) == "TIME_TAGS" for t in node.targets
        ):
            attached |= set(ast.literal_eval(node.value))
        if isinstance(node, ast.FunctionDef) and node.name == "estimate_reading_time":
            attached |= {
                r.value.value
                for r in ast.walk(node)
                if isinstance(r, ast.Return) and isinstance(r.value, ast.Constant)
            }
    assert {"0-1m", "0-5m", "30m+"} <= attached  # Both name sets were read.
    defaults = yaml.safe_load((ROLE / "defaults" / "main.yml").read_text())
    assert set(defaults["karakeep_k8s_pruner_auto_tags"]) == attached
