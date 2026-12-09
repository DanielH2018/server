import json
import re

import config_check
from hypothesis import given
from hypothesis import strategies as st

_KEY_TEXT = st.text(max_size=8).filter(lambda s: not re.fullmatch(r"-?[0-9]+", s))
_SCALARS = (
    st.none()
    | st.booleans()
    | st.integers(min_value=-(2**53), max_value=2**53)
    | st.floats(allow_nan=False, allow_infinity=False)
    | st.text(alphabet=st.characters(exclude_characters="\x00"), max_size=12)
)
_VALUES = st.recursive(
    _SCALARS,
    lambda inner: (
        st.lists(inner, max_size=4)
        | st.dictionaries(st.integers(0, 9) | _KEY_TEXT, inner, max_size=4)
    ),
    max_leaves=12,
)


def _php(value: object) -> str:
    """`value` as PHP's var_export writes it."""
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"
    assert isinstance(value, (dict, list))
    items = value.items() if isinstance(value, dict) else enumerate(value)
    body = "".join(f"  {_php(key)} => \n  {_php(item)},\n" for key, item in items)
    return f"array (\n{body})"


def _json_form(value: object) -> object:
    """What FreshRSS's json_encode makes of `value`: a 0..n-1 keyed array is a list."""
    if isinstance(value, list):
        return [_json_form(item) for item in value]
    if isinstance(value, dict):
        if list(value) == list(range(len(value))):
            return [_json_form(item) for item in value.values()]
        return {str(key): _json_form(item) for key, item in value.items()}
    return value


@given(_VALUES)
def test_var_export_output_parses_back_to_its_json_form(value) -> None:
    parsed = config_check.parse_var_export(f"<?php\nreturn {_php(value)};")

    assert json.dumps(parsed, sort_keys=True) == json.dumps(
        _json_form(value), sort_keys=True
    )


@given(
    st.text(alphabet="abcdefghijklmnop", min_size=6, max_size=12),
    st.data(),
)
def test_a_parse_error_never_quotes_a_string_from_the_file(secret, data) -> None:
    secret = "zq" + secret
    text = f"<?php\nreturn array (\n  'salt' => '{secret}',\n  'n' => 7,\n);"
    tokens = [token for _, token in config_check._tokens(text)]
    dropped = data.draw(st.integers(0, len(tokens) - 1))
    broken = " ".join(tokens[:dropped] + tokens[dropped + 1 :])

    assert secret not in _parse_error(broken)


def _parse_error(text: str) -> str:
    """The ParseError message for `text`, or empty when the dropped token was optional."""
    try:
        config_check.parse_var_export(text)
    except config_check.ParseError as exc:
        return str(exc)
    return ""
