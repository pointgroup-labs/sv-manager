import tomllib

import pytest
from toml import dump, get, merge

TREE = {
    "text": 'quote " backslash \\ line\nend tab\t é \x7f \x00',
    "yes": True,
    "number": -5,
    "share": 0.5,
    "empty": [],
    "list": ["a", "b"],
    "table": {"inner": {"deep-name_1": 1}, "own": 2},
}


def test_a_parser_reads_back_what_was_written():
    assert tomllib.loads(dump(TREE)) == TREE


def test_what_is_not_set_is_left_out():
    assert dump({"a": None, "b": {}, "c": {"d": None}}) == ""


def test_merge_goes_table_by_table():
    base = {"a": {"b": 1, "c": 2}, "d": 3}
    assert merge(base, {"a": {"b": 9}, "d": None}) == {"a": {"b": 9, "c": 2}}
    assert base["a"]["b"] == 1
    assert get(base, "a.c") == 2 and get(base, "d.x") is None


@pytest.mark.parametrize("tree", [{"a.b": 1}, {"a": [{"b": 1}]}, {"a": object()}])
def test_what_toml_cannot_say_is_refused(tree):
    with pytest.raises(ValueError):
        dump(tree)
