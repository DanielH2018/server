import json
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


def test_text_that_is_not_var_export_is_refused() -> None:
    with pytest.raises(config_check.ParseError):
        config_check.parse_var_export("<?php\nreturn array ( 'a' => foo() );")


def test_a_pinned_key_reads_ok_when_equal_and_drift_with_both_values_when_not() -> None:
    config = config_check.parse_var_export(SYSTEM_PHP)

    ok = config_check.verdict(
        "system", {"base_url": "https://freshrss.example.com"}, config
    )
    drift = config_check.verdict(
        "system",
        {"auth_type": "form", "limits.max_feeds": 131072, "api_enabled": 1},
        config,
    )

    assert ok == "freshrss-config-check: system ok"
    assert drift == (
        'freshrss-config-check: system drift; drift: auth_type="http_auth" (git: "form"), '
        "api_enabled=true (git: 1)"
    )


def test_a_null_pin_prints_the_live_value_and_a_missing_key_reads_absent() -> None:
    config = config_check.parse_var_export(SYSTEM_PHP)

    line = config_check.verdict(
        "system", {"auth_type": None, "archiving.keep_max": None, "nope": "x"}, config
    )

    assert line == (
        'freshrss-config-check: system drift; drift: nope=absent (git: "x"); '
        'unpinned: auth_type="http_auth", archiving.keep_max=absent'
    )


@pytest.mark.parametrize(
    "path",
    ["salt", "db.password", "smtp.username", "passwordHash", "extensions.Karakeep"],
)
def test_a_snapshot_naming_a_credential_is_refused(path: str) -> None:
    text = json.dumps({"system": {path: None}, "user": {}})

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
            }
        ),
    )

    status = config_check.main(snapshot, data)
    out = capsys.readouterr().out

    assert status == 0
    assert out.splitlines() == [
        "freshrss-config-check: system ok",
        "freshrss-config-check: user daniel ok; unpinned: archiving.keep_max=500",
    ]
    for secret in ("s3cr3t-salt", "db-pass", "hash"):
        assert secret not in out


def test_main_exits_zero_when_nothing_can_be_read(tmp_path, capsys) -> None:
    data = tmp_path / "data"
    _write(data / "config.php", "<?php\nreturn garbage;")

    status = config_check.main(tmp_path / "absent.json", data)
    assert status == 0
    assert capsys.readouterr().out.startswith("freshrss-config-check: error: snapshot:")

    snapshot = _write(tmp_path / "s.json", json.dumps({"system": {}, "user": {}}))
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
        json.dumps({"system": {"m": {"0": "a", "b": 1}}, "user": {}}),
    )

    status = config_check.main(snapshot, data)

    assert status == 0
    assert capsys.readouterr().out.splitlines()[0] == "freshrss-config-check: system ok"


def test_a_parse_error_never_quotes_a_string_from_the_file() -> None:
    with pytest.raises(config_check.ParseError) as raised:
        config_check.parse_var_export("<?php\nreturn array ( 'salt' 's3cr3t-salt' );")

    assert "s3cr3t" not in str(raised.value)
