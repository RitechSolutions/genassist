"""
Where a training file came from (GEN-169): the source it was read from and the
Data Preprocessing it went through, for the recipe of the version trained on it.

Each node that writes a training CSV (Train Data Source, Data Preprocessing)
keeps its lineage in a small JSON file beside it, like the column types: one
entry per node the data went through, the source first. The next node reads it
with the CSV it was given, so the recipe can only name nodes whose data was
really used, also when Train Model is tested on its own or runs on another
server. A CSV no such node wrote has no lineage.
"""

import ast
import hashlib
import io
import json
import logging
import re
import tokenize
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.modules.workflow.script_results import SCRIPT_REPORT

logger = logging.getLogger(__name__)

_MAX_TEXT = 1024

# What a recipe keeps of an entry and of a step. Anything else is left out, so
# the file can't carry other values into the recipe.
_ENTRY_TEXT_KEYS = (
    "node_id", "node_type", "name", "kind", "file_name", "file_id", "storage_provider",
    "storage_key", "sheet", "data_source_id", "query_hash", "query_parameters_hash", "code_sha256",
    "code_values_hash",
)
_STEP_TEXT_KEYS = ("id", "type", "label")
_STEP_COUNT_KEYS = ("rows_in", "rows_out", "columns_in", "columns_out", "runs")


def code_sha256(code: str) -> str:
    """The SHA-256 of a node's code."""
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def _count(value: Any) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _texts(value: Dict[str, Any], keys: Tuple[str, ...]) -> Dict[str, str]:
    return {key: str(value[key])[:_MAX_TEXT] for key in keys if value.get(key) not in (None, "")}


def _clean_step(step: Dict[str, Any]) -> Dict[str, Any]:
    return {**_texts(step, _STEP_TEXT_KEYS), **{key: _count(step.get(key)) for key in _STEP_COUNT_KEYS if key in step}}


def clean_lineage(value: Any) -> List[Dict[str, Any]]:
    """The entries of a node's lineage with only the known fields."""
    entries: List[Dict[str, Any]] = []
    for item in value if isinstance(value, list) else []:
        if not isinstance(item, dict):
            continue
        entry: Dict[str, Any] = _texts(item, _ENTRY_TEXT_KEYS)
        for key in ("rows_in", "rows_out"):
            if key in item:
                entry[key] = _count(item[key])
        if isinstance(item.get("steps"), list):
            entry["steps"] = [_clean_step(step) for step in item["steps"] if isinstance(step, dict)]
        entries.append(entry)
    return entries


def lineage_path(csv_path: Any) -> Path:
    """Where a CSV's lineage is kept: data.csv -> .data.lineage.json. Hidden, so
    it is not listed among a run's files."""
    path = Path(csv_path)
    return path.with_name(f".{path.stem}.lineage.json")


def write_lineage(csv_path: Any, entries: List[Dict[str, Any]]) -> None:
    """Keep where a node's CSV came from next to it. Never fails the node."""
    try:
        lineage_path(csv_path).write_text(json.dumps(clean_lineage(entries)), encoding="utf-8")
    except (OSError, ValueError, TypeError) as error:
        logger.warning("Could not save where %s came from: %s", Path(csv_path).name, error)


def read_lineage(csv_path: Any) -> List[Dict[str, Any]]:
    """Where a CSV came from, the source first; [] when that isn't known."""
    try:
        return clean_lineage(json.loads(lineage_path(csv_path).read_text(encoding="utf-8")))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as error:
        logger.warning("Could not read where %s came from: %s", Path(csv_path).name, error)
        return []


# --- Rows in and out of each Data Preprocessing step -------------------------
#
# The code the dialog generates marks each step with "# STEP_START:<id>:<type>"
# and "# STEP_END:<id>:<type>" comments. For a run, each marker becomes a call
# that notes the size of df at that point. The call takes the comment's place
# on its line, so line numbers in errors stay right, and the saved code (and its
# SHA-256) is untouched. Workflows saved before this need no change. The sizes
# come back beside the result (SCRIPT_REPORT), not in what the code prints.

_MARKER = re.compile(r"^#\s*STEP_(START|END):([^:\s]+):(\w+)\s*$")
_DISABLED = re.compile(r'^#\s*STEP_CONFIG:\{"enabled":\s*false\b')
_REPORT_FUNCTION = "_genassist_step_size"

# Keeps, per marker, how many times it was reached and df's size the last time.
# df is read through a lambda, so a marker where df isn't defined notes no size
# instead of failing the run.
_PRELUDE = f'''
{SCRIPT_REPORT} = {{}}
def {_REPORT_FUNCTION}(marker, read_df, _sizes={SCRIPT_REPORT}):
    runs = _sizes.get(marker, [0])[0] + 1
    try:
        rows, columns = read_df().shape
    except Exception:
        rows = columns = None
    _sizes[marker] = [runs, rows, columns]
'''


class StepSizes:
    """The steps in a node's preprocessing code, and their rows in and out in one run of it."""

    def __init__(self, python_code: str):
        self.steps: List[Dict[str, Any]] = []
        self.code = python_code
        self.prelude = ""
        markers = self._find_steps(python_code)
        if markers:
            self._add_reports(python_code, markers)

    def _find_steps(self, code: str) -> List[Tuple[int, int, str, int]]:
        """Fill ``steps`` and return each marker's (line, column, event, step index)."""
        try:
            tokens = list(tokenize.generate_tokens(io.StringIO(code).readline))
        except (tokenize.TokenError, SyntaxError):
            return []
        markers: List[Tuple[int, int, str, int]] = []
        start: Optional[Tuple[int, int, str, str]] = None
        disabled = False
        for token in tokens:
            if token.type != tokenize.COMMENT:
                continue
            row, column = token.start
            if start and _DISABLED.match(token.string):
                disabled = True
            marker = _MARKER.match(token.string)
            if not marker or token.line[:column].strip():
                continue
            event, step_id, step_type = marker.groups()
            if event == "START":
                start, disabled = (row, column, step_id, step_type), False
            elif start and start[2:] == (step_id, step_type):
                # A switched-off step keeps its markers but does nothing
                if not disabled:
                    index = len(self.steps)
                    self.steps.append({"id": step_id, "type": step_type})
                    markers += [(start[0], start[1], "START", index), (row, column, "END", index)]
                start = None
        return markers

    def _add_reports(self, code: str, markers: List[Tuple[int, int, str, int]]) -> None:
        lines = io.StringIO(code).readlines()
        for row, column, event, index in markers:
            line = lines[row - 1]
            ending = "\n" if line.endswith("\n") else ""
            lines[row - 1] = f'{line[:column]}{_REPORT_FUNCTION}("{event}:{index}", lambda: df){ending}'
        reporting = "".join(lines)
        try:
            ast.parse(reporting)
        except SyntaxError:
            # Hand-edited code with a marker where a statement can't go: run it as saved
            return
        self.code = reporting
        self.prelude = _PRELUDE

    def read(self, report: Any) -> None:
        """Fill in the steps' sizes from a run's report (see SCRIPT_REPORT)."""
        sizes = report if isinstance(report, dict) else {}

        def size(event: str, index: int) -> List[Optional[int]]:
            value = sizes.get(f"{event}:{index}")
            return [_count(item) for item in value] if isinstance(value, list) and len(value) == 3 else [0, None, None]

        for index, step in enumerate(self.steps):
            (started, rows_in, columns_in), (ended, rows_out, columns_out) = size("START", index), size("END", index)
            # A step that ran several times has no single rows in and out
            once = started == 1 and ended == 1
            step.update(
                rows_in=rows_in if once else None,
                rows_out=rows_out if once else None,
                columns_in=columns_in if once else None,
                columns_out=columns_out if once else None,
            )
            if started and started > 1:
                step["runs"] = started
