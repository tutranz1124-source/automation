import pytest

from automation.json_boundary import decode_json_object


@pytest.mark.parametrize("raw", [
    b'{"decision":"DONE","decision":"CONTINUE"}',
    b'{"envelope":{"iteration":1,"iter\\u0061tion":2}}',
    b'{"items":[{"key":1,"key":2}]}',
    b'{"value":NaN}',
    b'{"value":Infinity}',
    b'{"value":-Infinity}',
    b'[]', b'null', b'{"value":"\xff"}',
    b'{} trailing',
])
def test_ambiguous_or_invalid_json_rejected(raw):
    with pytest.raises(ValueError):
        decode_json_object(raw)


def test_distinct_nested_keys_and_patch_preserved():
    raw = b'{"envelope":{"iteration":1},"iteration":2,"patch":"a\\nb\\n"}'
    assert decode_json_object(raw) == {
        "envelope": {"iteration": 1}, "iteration": 2, "patch": "a\nb\n"}
