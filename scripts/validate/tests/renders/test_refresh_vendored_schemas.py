"""The schema refresher: the tag it derives and what it keeps of a file.

Run: uv run pytest scripts/validate/tests/renders/test_refresh_vendored_schemas.py
"""

from validate.refresh_vendored_schemas import (
    without_descriptions,
)


def test_descriptions_are_dropped_but_a_field_named_description_stays():
    schema = {
        "description": "an object",
        "properties": {
            "description": {"type": "string", "description": "the field's own text"}
        },
    }
    assert without_descriptions(schema) == {
        "properties": {"description": {"type": "string"}}
    }
