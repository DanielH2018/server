"""A reader returns a value only when every copy of it in the source agrees."""

import pytest

from docs.doc_values_lib.readers import match


def _source(tmp_path, text):
    path = tmp_path / "source.sh"
    path.write_text(text)
    return path


def test_copies_that_disagree_are_flagged(tmp_path):
    path = _source(tmp_path, "ssh -o ConnectTimeout=10\nssh -o ConnectTimeout=30\n")
    with pytest.raises(ValueError, match=r"expected one value, found \['10', '30'\]"):
        match(r"ConnectTimeout=(\d+)")(path)
