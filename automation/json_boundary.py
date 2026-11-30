"""Strict external JSON objects; contract validation remains a separate step."""
import json


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON object key")
        result[key] = value
    return result


def _invalid_constant(_value):
    raise ValueError("Non-finite JSON number")


def decode_json_object(data: bytes) -> dict:
    """Call only after enforcing the applicable byte limit."""
    value = json.loads(data.decode("utf-8", errors="strict"),
                       object_pairs_hook=_unique_object,
                       parse_constant=_invalid_constant)
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return value
