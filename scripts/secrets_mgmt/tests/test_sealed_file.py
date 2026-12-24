"""What `sealed_file` reports about a file's text, on synthetic dotenvs.

No case runs sops. The fixture ciphertext is built by concatenation, so no line of this file
opens with a SOPS MAC line and the protected-edits hook keeps it editable.

Run: uv run pytest scripts/secrets_mgmt/tests/test_sealed_file.py
"""

import pytest

from secrets_mgmt.sealed_file import ciphertext_problems, file_recipients

ENC = "ENC[" + "AES256_GCM,data:Zz==,iv:Yy=,tag:Xx==,type:str]"
_METADATA = [
    "sops_age__list_0__map_recipient=age1one",
    "sops_lastmodified=2026-10-15T00:00:01Z",
    "sops_mac=" + ENC,
    "sops_version=3.13.3",
]


def _dotenv(**body: str) -> str:
    return "\n".join([f"{k}={v}" for k, v in body.items()] + _METADATA) + "\n"


def test_ciphertext_and_the_metadata_sops_writes_are_clean():
    armor = (
        "-----BEGIN AGE ENCRYPTED FILE-----\\nYWdl\\nZGF0YQ\\n"
        "-----END AGE ENCRYPTED FILE-----\\n"
    )
    text = _dotenv(a=ENC, b=ENC) + "sops_unencrypted_suffix=_unencrypted\n"
    text += f"sops_age__list_1__map_enc={armor}\n"
    assert ciphertext_problems("f", text) == []


def test_a_plaintext_value_is_flagged_by_name_alone():
    found = ciphertext_problems("f", _dotenv(a=ENC, b="hunter2"))
    assert found == ["f: b is not SOPS ciphertext"]


@pytest.mark.parametrize(
    "line",
    [
        "sops_note=hunter2",
        "sops_version=hunter2",
        "sops_lastmodified=hunter2",
        "sops_unencrypted_suffix=hunter2",
        "sops_shamir_threshold=1",
        "sops_unencrypted_suffix=_note",
        "sops_age__list_0__map_recipient=hunter2",
        "sops_age__list_0__map_enc=hunter2",
        "sops_mac=hunter2",
        "sops_age__list_0__map_note=hunter2",
    ],
)
def test_a_sops_line_sops_does_not_write_is_flagged(line):
    name = line.partition("=")[0]
    kept = [ln for ln in _dotenv(a=ENC).splitlines() if not ln.startswith(name + "=")]
    found = ciphertext_problems("f", "\n".join(kept + [line]) + "\n")
    assert found == [f"f: {name} is a `sops_` line SOPS does not write"]


@pytest.mark.parametrize(
    ("line", "problem"),
    [
        ("a=hunter2", "f: line 6 repeats the key of line 1"),
        ("=hunter2", "f: line 6 is not a `key=value` line"),
        ("hunter2", "f: line 6 is not a `key=value` line"),
        ("# a_key=hunter2", "f: line 6 is a comment, which sops never writes"),
    ],
    ids=["repeated-key", "blank-key", "bare-word", "comment"],
)
def test_a_line_no_parsed_check_can_see_is_flagged_by_number(line, problem):
    found = ciphertext_problems("f", _dotenv(a=ENC) + line + "\n")
    assert problem in found
    assert "hunter2" not in " ".join(found)


def test_the_recipients_come_from_the_metadata():
    text = _dotenv(a=ENC) + "sops_age__list_1__map_recipient=age1two\n"
    assert file_recipients(text) == {"age1one", "age1two"}
