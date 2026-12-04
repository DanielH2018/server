from lib.jinja_strings import jinja_strings


def test_nested_templates_are_found_in_document_order():
    value = {
        "a": "{{ x }}",
        "b": [{"c": "{% if y %}z{% endif %}"}, ["{{ w }}"]],
    }
    assert list(jinja_strings(value)) == [
        "{{ x }}",
        "{% if y %}z{% endif %}",
        "{{ w }}",
    ]


def test_plain_strings_keys_and_other_scalars_are_skipped():
    value = {"{{ key }}": ["plain", 3, None, True, 1.5], "d": {"e": "x } y"}}
    assert list(jinja_strings(value)) == []
