"""Comparing values stored in JSON columns."""

from typing import Any


def same_json(first: Any, second: Any) -> bool:
    """Equal as JSON values: Python takes true and 1 for equal, a model does not."""
    if isinstance(first, bool) or isinstance(second, bool):
        return first is second
    if isinstance(first, dict) and isinstance(second, dict):
        return first.keys() == second.keys() and all(same_json(first[key], second[key]) for key in first)
    if isinstance(first, (list, tuple)) and isinstance(second, (list, tuple)):
        return len(first) == len(second) and all(map(same_json, first, second))
    return first == second
