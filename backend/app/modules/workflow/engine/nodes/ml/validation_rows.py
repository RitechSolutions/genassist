"""The rows a version was scored on, kept with the version.

One row for each scored one: its number in the data the Train Model node received
(the first data row is 1), its date when the data has one, and the actual and the
predicted value in the target's own units or labels. All rows are kept as they
were scored, so scoring them again gives the version's scores.

They are stored as one Parquet value: a few bytes a row, and exact numbers.
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from app.modules.workflow.engine.nodes.ml import ml_utils


@dataclass(frozen=True)
class Scored:
    """Predictions as they were scored: ids are the rows' labels in the training
    data, and classes are still the model's codes."""

    ids: np.ndarray
    actual: np.ndarray
    predicted: np.ndarray


@dataclass(frozen=True)
class SavedRows:
    scored_by: str
    row_count: int
    data: bytes


def date_column_for(split_method: str, date_column: Optional[str], feature_engineering: Sequence[Any]) -> Optional[str]:
    """The time-based split's date column, else the only one Date-Time Features read."""
    if split_method == "time_based":
        return date_column or None
    read = {
        item.get("datetimeColumn")
        for item in feature_engineering or []
        if isinstance(item, dict) and item.get("strategy") == "datetime_features" and item.get("datetimeColumn")
    }
    return read.pop() if len(read) == 1 else None


def _values(actual: np.ndarray, predicted: np.ndarray, classes: Optional[List[Any]]) -> Dict[str, pa.Array]:
    if classes is None:
        return {"actual": pa.array(actual), "predicted": pa.array(predicted)}
    try:
        labels = pa.array(classes)
    except (pa.ArrowInvalid, pa.ArrowTypeError):  # labels of several kinds, such as 1 and "a"
        labels = pa.array([str(label) for label in classes])
    return {
        name: labels.take(pa.array(codes.astype("int64")))
        for name, codes in (("actual", actual), ("predicted", predicted))
    }


def build(
    scored: Scored, scored_by: str, source_rows: pd.Series, dates: Optional[pd.Series], classes: Optional[List[Any]]
) -> SavedRows:
    """The scored rows as they are stored, in the order of the data. source_rows and
    dates are the training data's, by row label; classes the labels in code order."""
    numbers = source_rows.loc[scored.ids].to_numpy()
    order = np.argsort(numbers, kind="stable")
    columns: Dict[str, Any] = {"row": pa.array(numbers[order].astype("int64"))}
    if dates is not None:
        # Numbers sort a time split but aren't dates (20240105, week 12): kept as written.
        numeric = pd.api.types.is_numeric_dtype(dates.dtype)
        when = dates.astype("string") if numeric else pd.Series(ml_utils.parse_date_column(dates))
        when = when.loc[scored.ids]
        columns["date"] = pa.Array.from_pandas(when.iloc[order])
    actual, predicted = (np.asarray(values).ravel()[order] for values in (scored.actual, scored.predicted))
    columns.update(_values(actual, predicted, classes))
    target = io.BytesIO()
    pq.write_table(pa.table(columns), target, compression="zstd")
    return SavedRows(scored_by, len(order), target.getvalue())


def read(data: bytes, offset: int = 0, limit: Optional[int] = None) -> List[Dict[str, Any]]:
    """Saved rows as plain values, from offset on. A value JSON can't hold is None."""
    table = pq.read_table(io.BytesIO(data)).slice(offset, limit)
    rows = table.to_pylist()
    for row in rows:
        date = row.get("date")
        if date is not None and not isinstance(date, str):
            row["date"] = pd.Timestamp(date).isoformat()
        for name in ("actual", "predicted"):
            if isinstance(row[name], float) and not np.isfinite(row[name]):
                row[name] = None
    return rows
