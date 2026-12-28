"""Text and node-reference helpers shared by the evaluation grading modules.

Kept free of DB, engine and ORM imports so rule modules can use them without
importing the test-suite service (which imports the rule modules in turn).
"""

from __future__ import annotations

import ast
import json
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
# The same three where a prediction is written into text, as JSON or as Python shows it.
_TEXT_VALUE = r"""(?:"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|null|None)"""
_TEXT_VERSION = rf"""["']model_version["']\s*:\s*{_TEXT_VALUE}\s*,\s*["']model_version_id["']\s*:\s*{_TEXT_VALUE}"""
_TEXT_TIME = rf"""\s*,\s*["']predicted_at["']\s*:\s*{_TEXT_VALUE}"""
_TIME_IN_TEXT = re.compile(_TEXT_TIME)
_STAMP_IN_TEXT = re.compile(rf"({_TEXT_VERSION}){_TEXT_TIME}")
_WHOLE_STAMP_IN_TEXT = re.compile(rf"\s*,\s*{_TEXT_VERSION}{_TEXT_TIME}|{_TEXT_VERSION}{_TEXT_TIME}(?:\s*,\s*)?")
# Said once another version is promoted, about the pin and not about the prediction.
_RETIRED_PIN_WARNING = re.compile(r"This node is pinned to v\d+ of .*, which is retired\. ", re.DOTALL)


def without_prediction_stamp(actual: Any, expected: Any) -> Tuple[Any, Any]:
    """Both values without what differs between two equal predictions: the time, the
    warning that a pinned version was retired, and the version when the expected value
    was saved without one. A version saved in the expected value is still compared.
    Predictions written into text are read the same way."""
    if isinstance(actual, str) and isinstance(expected, str):
        return _text_without_stamp(actual, expected)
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
        actual, expected = _without_retired_pin(actual), _without_retired_pin(expected)
    for key in actual.keys() & expected.keys():
        actual[key], expected[key] = without_prediction_stamp(actual[key], expected[key])
    return actual, expected


def _text_without_stamp(actual: str, expected: str) -> Tuple[str, str]:
    if not _STAMP_IN_TEXT.search(actual):
        return actual, expected
    if _STAMP_IN_TEXT.search(expected):
        return _STAMP_IN_TEXT.sub(r"\1", actual), _STAMP_IN_TEXT.sub(r"\1", expected)
    if _TIME_IN_TEXT.search(expected):
        # Part of a row, copied from after where its version starts.
        return _STAMP_IN_TEXT.sub(r"\1", actual), _TIME_IN_TEXT.sub("", expected)
    return _WHOLE_STAMP_IN_TEXT.sub("", actual), expected


def _without_retired_pin(output: Dict[str, Any]) -> Dict[str, Any]:
    warnings = output.get("warnings")
    if not isinstance(warnings, list):
        return output
    kept = [item for item in warnings if not (isinstance(item, str) and _RETIRED_PIN_WARNING.match(item))]
    if len(kept) == len(warnings):
        return output
    # The step leaves the key out when it has nothing to warn about.
    return {key: kept if key == "warnings" else value for key, value in output.items() if key != "warnings" or kept}


def same_output_text(actual: Any, expected: Any) -> bool:
    """Whether an output reads exactly as the expected text. An output holding predictions
    is read without their time, and without their version when the expected text has none."""
    text = reply_text(actual)
    if text and text == normalize_text(expected):
        return True
    bare_text, wanted_text = _text_without_stamp(text, normalize_text(expected))
    if bare_text != text and bare_text == wanted_text:
        return True
    saved = _as_structure(expected)
    if saved is None:
        return False
    bare, wanted = without_prediction_stamp(actual, saved)
    # Only predictions get this second reading; any other text is compared as it is.
    return bare != actual and normalize_text(bare) == normalize_text(wanted)


def output_text_contains(actual: Any, expected: Any) -> bool:
    """Whether the expected text is in an output, ignoring case, with predictions read
    as same_output_text reads them."""
    wanted = normalize_text(expected).casefold()
    if wanted in reply_text(actual).casefold() or same_output_text(actual, expected):
        return True
    text, wanted_text = _text_without_stamp(reply_text(actual), normalize_text(expected))
    if text != reply_text(actual) and wanted_text.casefold() in text.casefold():
        return True
    bare = _bare_predictions(actual)
    return bare != actual and wanted in reply_text(bare).casefold()


def _bare_predictions(value: Any) -> Any:
    if isinstance(value, list):
        return [_bare_predictions(item) for item in value]
    if not isinstance(value, dict):
        return value
    stamp = _PREDICTION_STAMP if _PREDICTION_STAMP <= value.keys() else frozenset()
    value = _without_retired_pin(value) if stamp else value
    return {key: _bare_predictions(item) for key, item in value.items() if key not in stamp}


def _as_structure(value: Any) -> Any:
    """The object or list a value is, or that its text writes as JSON or as an output is shown."""
    if isinstance(value, list) or (isinstance(value, dict) and not isinstance(value.get("value", value.get("text")), str)):
        return value
    text = normalize_text(value)
    if text[:1] not in ("{", "["):
        return None
    for read in (json.loads, ast.literal_eval):
        try:
            found = read(text)
        except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
            continue
        return found if isinstance(found, (dict, list)) else None
    return None
