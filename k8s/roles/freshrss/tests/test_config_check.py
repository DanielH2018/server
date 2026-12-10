import json
import sqlite3
from collections.abc import Mapping
from pathlib import Path

import config_check
import pytest
import yaml

ROLE = Path(__file__).resolve().parents[1]

# The shape PHP's var_export writes, as FreshRSS saves data/config.php.
SYSTEM_PHP = """<?php
return array (
  'environment' => 'production',
  'salt' => 's3cr3t-salt',
  'base_url' => 'https://freshrss.example.com',
  'title' => 'Dan\\'s \\\\ feeds',
  'auth_type' => 'http_auth',
  'api_enabled' => true,
  'limits' =>
  array (
    'max_feeds' => 131072,
    'ratio' => 1.5,
  ),
  'db' =>
  array (
    'type' => 'sqlite',
    'password' => 'db-pass',
  ),
  'internal_host_allowlist' =>
  array (
    0 => 'feed-cache.homelab.svc.cluster.local:80',
  ),
  'extensions' =>
  (object) array(
     'ToggleSidebar' => NULL,
  ),
  'curl_options' =>
  array (
  ),
);"""


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _live(pins: Mapping[str, object], config: object) -> dict[str, object]:
    return {path: config_check.lookup(config, path) for path in pins}


def _feed_db(path: Path, feeds: list[tuple[str, str, str | None]]) -> Path:
    """A db.sqlite with FreshRSS's `feed` columns the check reads, one row per (name, url, attributes)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE feed (id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT NOT NULL,"
        " kind SMALLINT DEFAULT 0, name TEXT NOT NULL, attributes TEXT)"
    )
    conn.executemany("INSERT INTO feed (name, url, attributes) VALUES (?, ?, ?)", feeds)
    conn.commit()
    conn.close()
    return path


def test_parses_the_var_export_freshrss_writes() -> None:
    config = config_check.parse_var_export(SYSTEM_PHP)

    assert isinstance(config, dict)
    assert config["title"] == "Dan's \\ feeds"
    assert config["api_enabled"] is True
    assert config["limits"] == {"max_feeds": 131072, "ratio": 1.5}
    assert config["internal_host_allowlist"] == [
        "feed-cache.homelab.svc.cluster.local:80"
    ]
    assert config["extensions"] == {"ToggleSidebar": None}
    assert config["curl_options"] == []


def test_a_pinned_key_reads_ok_when_equal_and_drift_with_both_values_when_not() -> None:
    config = config_check.parse_var_export(SYSTEM_PHP)

    ok_pins = {"base_url": "https://freshrss.example.com"}
    drift_pins = {"auth_type": "form", "limits.max_feeds": 131072, "api_enabled": 1}
    ok = config_check.verdict("system", ok_pins, _live(ok_pins, config))
    drift = config_check.verdict("system", drift_pins, _live(drift_pins, config))

    assert ok == "freshrss-config-check: system ok"
    assert drift == (
        'freshrss-config-check: system drift; drift: auth_type="http_auth" (git: "form"), '
        "api_enabled=true (git: 1)"
    )


def test_a_null_pin_prints_the_live_value_and_a_missing_key_reads_absent() -> None:
    config = config_check.parse_var_export(SYSTEM_PHP)

    pins = {"auth_type": None, "archiving.keep_max": None, "nope": "x"}
    line = config_check.verdict("system", pins, _live(pins, config))

    assert line == (
        'freshrss-config-check: system drift; drift: nope=absent (git: "x"); '
        'unpinned: auth_type="http_auth", archiving.keep_max=absent'
    )


@pytest.mark.parametrize("path", ["salt", "db.password", "extensions.Karakeep"])
def test_a_snapshot_naming_a_credential_is_refused(path: str) -> None:
    text = json.dumps({"system": {path: None}, "user": {}, "xpath": {}})

    with pytest.raises(config_check.SecretPath):
        config_check.load_snapshot(text)


def test_the_role_snapshot_names_no_credential_and_both_scopes() -> None:
    defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text(encoding="utf-8"))

    snapshot = config_check.load_snapshot(
        json.dumps(defaults["freshrss_k8s_app_config"])
    )

    assert "base_url" in snapshot.system
    assert "archiving.keep_max" in snapshot.user


def test_main_prints_a_line_per_file_and_no_unnamed_value(tmp_path, capsys) -> None:
    data = tmp_path / "data"
    _write(data / "config.php", SYSTEM_PHP)
    _write(
        data / "users/daniel/config.php",
        "<?php\nreturn array (\n  'passwordHash' => 'hash',\n  'archiving' => \n"
        "  array (\n    'keep_max' => 500,\n  ),\n);",
    )
    snapshot = _write(
        tmp_path / "app-config.json",
        json.dumps(
            {
                "system": {"base_url": "https://freshrss.example.com"},
                "user": {"archiving.keep_max": None},
                "xpath": {},
            }
        ),
    )

    status = config_check.main(snapshot, data)
    out = capsys.readouterr().out

    assert status == 0
    assert out.splitlines() == [
        "freshrss-config-check: system ok",
        "freshrss-config-check: user daniel ok; unpinned: archiving.keep_max=500",
        f"freshrss-config-check: user daniel xpath missing ({data / 'users/daniel/db.sqlite'})",
    ]
    for secret in ("s3cr3t-salt", "db-pass", "hash"):
        assert secret not in out


def test_main_exits_zero_when_nothing_can_be_read(tmp_path, capsys) -> None:
    data = tmp_path / "data"
    _write(data / "config.php", "<?php\nreturn garbage;")

    status = config_check.main(tmp_path / "absent.json", data)
    assert status == 0
    assert capsys.readouterr().out.startswith("freshrss-config-check: error: snapshot:")

    snapshot = _write(
        tmp_path / "s.json", json.dumps({"system": {}, "user": {}, "xpath": {}})
    )
    status = config_check.main(snapshot, data)
    assert status == 0
    assert capsys.readouterr().out.splitlines() == [
        "freshrss-config-check: system unreadable: unexpected 'garbage'",
        "freshrss-config-check: user missing (no users/*/config.php)",
    ]


def test_a_mixed_key_array_compares_by_its_json_form(tmp_path, capsys) -> None:
    data = tmp_path / "data"
    _write(
        data / "config.php",
        "<?php\nreturn array ( 'm' => array ( 0 => 'a', 'b' => 1 ) );",
    )
    snapshot = _write(
        tmp_path / "s.json",
        json.dumps({"system": {"m": {"0": "a", "b": 1}}, "user": {}, "xpath": {}}),
    )

    status = config_check.main(snapshot, data)

    assert status == 0
    assert capsys.readouterr().out.splitlines()[0] == "freshrss-config-check: system ok"


def test_a_parse_error_never_quotes_a_string_from_the_file() -> None:
    with pytest.raises(config_check.ParseError) as raised:
        config_check.parse_var_export("<?php\nreturn array ( 'salt' 's3cr3t-salt' );")

    assert "s3cr3t" not in str(raised.value)


def test_xpath_feeds_read_ok_drift_unpinned_and_absent_against_the_map(
    tmp_path,
) -> None:
    db = _feed_db(
        tmp_path / "users/daniel/db.sqlite",
        [
            (
                "Blog",
                "https://blog.example",
                json.dumps({"xpath": {"item": "//article"}}),
            ),
            (
                "Site.com news",
                "https://news.example",
                json.dumps({"xpath": {"item": "//li"}}),
            ),
            ("New", "https://new.example", json.dumps({"xpath": {"item": "//div"}})),
            ("Plain RSS", "https://rss.example/feed", json.dumps({"ttl": 3600})),
        ],
    )
    pins = {
        "Blog": {"item": "//article"},
        "Site.com news": {"item": "//ul/li"},
        "Gone": {"item": "//p"},
    }

    line = config_check.check_xpath("user daniel", pins, db)

    assert line == (
        "freshrss-config-check: user daniel xpath drift; drift: "
        'Site.com news={"item": "//li"} (git: {"item": "//ul/li"}), '
        'Gone=absent (git: {"item": "//p"}); unpinned: New={"item": "//div"}'
    )


def test_xpath_line_prints_no_credential_from_the_feed_row(tmp_path) -> None:
    attributes = {
        "xpath": {"item": "//article"},
        "curl_params": {"10005": "feeduser:curl-s3cret"},
    }
    db = _feed_db(
        tmp_path / "users/daniel/db.sqlite",
        [
            (
                "Blog",
                "https://feeduser:url-s3cret@blog.example/",
                json.dumps(attributes),
            ),
            ("Broken", "https://broken.example", '{"curl_params": "raw-s3cret"'),
        ],
    )

    line = config_check.check_xpath("user daniel", {}, db)

    assert line == (
        'freshrss-config-check: user daniel xpath ok; unpinned: Blog={"item": "//article"}'
    )
    assert "s3cret" not in line


def test_an_unreadable_feed_database_prints_only_the_error_type(tmp_path) -> None:
    db = _write(tmp_path / "users/daniel/db.sqlite", "not a database: s3cret")

    line = config_check.check_xpath("user daniel", {}, db)

    assert line == "freshrss-config-check: user daniel xpath unreadable: DatabaseError"
