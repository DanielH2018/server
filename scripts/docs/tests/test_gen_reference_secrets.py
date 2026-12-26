"""Tests for scripts/docs/reference/secrets.py.

The page this generates is committed and served behind SSO, so the assertion that
matters is about what the generator READS, not what it prints.

Run: uv run pytest scripts/docs/tests/test_gen_reference_secrets.py
"""

import builtins
import datetime as dt
import io
import textwrap

from docs.reference import secrets as g

TODAY = dt.date(2026, 8, 24)


def _registry(tmp_path):
    path = tmp_path / "secret_rotation.yml"
    path.write_text(
        textwrap.dedent("""\
        entries:
          arr_autoblock_push_token:
            last_rotated: '2026-08-10'
            tier: assisted
          authelia_storage_key:
            last_rotated: '2025-10-08'
            tier: pinned
          some_external_thing:
            last_rotated: '2026-01-02'
            tier: external
        """)
    )
    return path


def test_reads_only_the_plaintext_registry(tmp_path, monkeypatch):
    """The whole safety property, asserted behaviourally.

    A generator that can reach secrets/values/ is one bug away from committing plaintext
    credentials into a browsable page. `Path.read_text` opens through `io.open`, so both
    names are recorded.
    """
    registry = _registry(tmp_path)
    opened: list[str] = []

    real_open = builtins.open

    def recording_open(file, *args, **kwargs):
        opened.append(str(file))
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", recording_open)
    monkeypatch.setattr(io, "open", recording_open)
    g.build_rows(registry, TODAY)

    assert set(opened) == {str(registry)}


def test_never_spawns_a_subprocess(tmp_path, monkeypatch):
    """Decryption would have to shell out; nothing here may."""
    registry = _registry(tmp_path)

    def explode(*args, **kwargs):
        raise AssertionError(f"generator spawned a subprocess: {args}")

    monkeypatch.setattr("subprocess.run", explode)
    monkeypatch.setattr("subprocess.Popen", explode)
    g.build_rows(registry, TODAY)


def test_due_dates_come_from_secret_rotation(tmp_path):
    """Not a second implementation: the due dates come from the rotation tool's own module.

    Two implementations would drift, and the page would then disagree with the audit cron that
    actually pages.
    """
    from secrets_mgmt.secrets_lib.registry_model import Entry
    from secrets_mgmt.secrets_lib.secret_registry import due_date

    rows = {r["name"]: r for r in g.build_rows(_registry(tmp_path), TODAY)}
    expected = due_date(
        "arr_autoblock_push_token", Entry("assisted", dt.date(2026, 8, 10))
    )
    assert expected is not None
    row = rows["arr_autoblock_push_token"]
    assert row["due"] == expected.isoformat()
    assert (row["tier"], row["last_rotated"]) == ("assisted", "2026-08-10")


def test_pinned_tier_is_rendered_first(tmp_path):
    """pinned is the tier where following the generic procedure causes damage."""
    out = g.render_markdown(g.build_rows(_registry(tmp_path), TODAY))
    assert out.index("## pinned") < out.index("## assisted")
    assert "DANGER" in out
