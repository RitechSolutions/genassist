"""Text and node-reference helpers shared by the evaluation grading modules.

Kept free of DB, engine and ORM imports so rule modules can use them without
importing the test-suite service (which imports the rule modules in turn).
"""

from __future__ import annotations

import re
from typing import Any, Dict, Tuple

_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE
)


def normalize_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    # Unwrap single-key string wrapper dicts produced by both the frontend
    # (expected_output fallback) and the execution engine (actual_output).
    # Supported keys: "value" (execution wrapper) and "text" (legacy frontend wrapper).
    if isinstance(value, dict):
        for key in ("value", "text"):
            if list(value.keys()) == [key] and isinstance(value[key], str):
                return value[key].strip()
    return str(value).strip()


def reply_text(value: Any) -> str:
    """The reply live chat would show: a dict's message or response, else the whole value."""
    if isinstance(value, dict):
        for key in ("message", "response"):
            text = value.get(key)
            if isinstance(text, str) and text:
                return text.strip()
    return normalize_text(value)


def names_equal(first: Any, second: Any) -> bool:
    return normalize_text(first).lower() == normalize_text(second).lower()


def node_matches_selector(node: Dict[str, Any], selector: Any) -> bool:
    """Match a trace node by exact id or case-insensitive display label."""
    return node.get("id") == selector or names_equal(node.get("label"), selector)


def display_name(value: Any, labels: Dict[str, str], fallback: str = "unknown node") -> str:
    """Human name for a node/tool reference: its resolved label, the value itself
    when it already reads as a name, or a neutral fallback instead of a raw id."""
    text = str(value or "").strip()
    if not text:
        return fallback
    label = labels.get(text)
    if label:
        return label
    # MCP tool ids are "{nodeId}:{toolName}"; the tool name half is readable.
    prefix, _, suffix = text.partition(":")
    if suffix and _UUID_RE.match(prefix):
        return suffix
    return fallback if _UUID_RE.match(text) else text


# What an ML Model Inference step says about each prediction, besides the prediction.
_PREDICTION_STAMP = frozenset({"model_version", "model_version_id", "predicted_at"})


def without_prediction_stamp(actual: Any, expected: Any) -> Tuple[Any, Any]:
    """Both JSON values without what differs between two equal predictions: the time,
    and the version when the expected value was saved without one. A version saved in
    the expected value is still compared."""
    if isinstance(actual, list) and isinstance(expected, list) and len(actual) == len(expected):
        pairs = [without_prediction_stamp(a, e) for a, e in zip(actual, expected, strict=True)]
        return [a for a, _ in pairs], [e for _, e in pairs]
    if not isinstance(actual, dict) or not isinstance(expected, dict):
        return actual, expected
    actual, expected = dict(actual), dict(expected)
    if _PREDICTION_STAMP <= actual.keys():
        for key in _PREDICTION_STAMP:
            if key == "predicted_at" or key not in expected:
                actual.pop(key)
        expected.pop("predicted_at", None)
    for key in actual.keys() & expected.keys():
        actual[key], expected[key] = without_prediction_stamp(actual[key], expected[key])
    return actual, expected
