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
