"""
Which rows a model was trained on, kept in its file as one 64-bit hash per row.

With a random split, most of a new run's validation rows were in the live
version's training rows, so the live version looks better on them than it is.
The hashes let the quality gate leave those rows out. They hold no data values,
but whoever has the file can check whether a row they guess was trained on.

A row is known by its values in the model's columns: features, target, the ratio
baseline and a time-based split's date and group. Two rows with the same values count as
the same row. A row whose values were changed since counts as a new one, also
when a step before Train Model changes them all, such as one that scales by the
whole file's average.
"""

from typing import Any, Dict, Optional, Sequence

import numpy as np
import pandas as pd

RECORD_KEY = "training_rows"
_FORMAT = 1
_MULTIPLIER = np.uint64(0x100000001B3)


_DATE = r"^\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}.*)?$"


def _same_text(text: pd.Series) -> pd.Series:
    """The text, with one spelling per moment for dates: a column of them is
    written without times when all are midnight, with as many decimals as its most
    precise value, and with a time zone as Z or as +00:00."""
    is_date = text.str.match(_DATE)
    if not is_date.any():
        return text
    moments = pd.to_datetime(text[is_date], format="ISO8601", utc=True, errors="coerce").dropna()
    same = text.copy()
    same.loc[moments.index] = moments.dt.strftime("%Y-%m-%d %H:%M:%S.%f")
    return same


def _about_12_digits(numbers: np.ndarray) -> np.ndarray:
    """The same decimal can differ in its last digit depending on how it was
    written and read, which would make a row it was trained on look new."""
    fraction, exponent = np.frexp(numbers)
    rounded = np.ldexp(np.round(fraction * 2.0**40) / 2.0**40, exponent)
    # Whole numbers, such as a long id or 20260630120010, are exact as they are.
    # + 0.0 turns -0.0 into 0.0.
    return np.where(numbers == np.floor(numbers), numbers, rounded) + 0.0


def _column_hashes(values: pd.Series) -> np.ndarray:
    """One hash per value. 1, 1.0 and "1" agree, and so do True and "True", as one
    other value in a column can change how all of it is read."""
    missing = values.isna().to_numpy()
    if values.dtype in (np.float32, np.float16) or pd.api.types.is_datetime64_any_dtype(values):
        # 0.1 as a short decimal is 0.10000000149; its text is 0.1. A date's
        # number would be its nanoseconds, which its text doesn't match.
        values = values.astype(str)
    values = values.astype(object)
    numbers = pd.to_numeric(values, errors="coerce").to_numpy(dtype=float, na_value=np.nan, copy=True)
    is_text = np.isnan(numbers) & ~missing
    if is_text.any():
        text = values[is_text].map(str)
        true_or_false = text.str.lower().map({"true": 1.0, "false": 0.0}).to_numpy(dtype=float)
        numbers[is_text] = true_or_false
        is_text[is_text] = np.isnan(true_or_false)
    hashes = pd.util.hash_array(_about_12_digits(np.where(np.isnan(numbers), 0.0, numbers)))
    hashes[missing] = np.uint64(1)
    if is_text.any():
        hashes[is_text] = pd.util.hash_array(_same_text(values[is_text].map(str).reset_index(drop=True)).to_numpy(dtype=object))
    return hashes


def row_hashes(df: pd.DataFrame, row_ids: np.ndarray, columns: Sequence[str]) -> np.ndarray:
    """One hash per row, of its values in these columns (their order doesn't matter)."""
    rows = df.loc[row_ids]
    combined = np.zeros(len(rows), dtype=np.uint64)
    for column in sorted(set(columns)):
        combined = (combined ^ _column_hashes(rows[column])) * _MULTIPLIER
    return pd.util.hash_array(combined)


def record(df: pd.DataFrame, row_ids: np.ndarray, columns: Sequence[str]) -> Dict[str, Any]:
    """What a model file keeps about the rows it was trained on."""
    columns = sorted(set(columns))
    return {
        "format": _FORMAT,
        "columns": columns,
        # Plain bytes: 8 per row, and nothing for the safe model loader to refuse.
        "hashes": np.unique(row_hashes(df, row_ids, columns)).astype("<u8").tobytes(),
    }


def trained_on(saved: Any, hashes: np.ndarray, columns: Sequence[str]) -> Optional[np.ndarray]:
    """Which of the rows with these hashes (row_hashes of the same columns) the
    model with this record was trained on, or None when it has no usable record."""
    if not isinstance(saved, dict) or saved.get("format") != _FORMAT or not isinstance(saved.get("hashes"), bytes):
        return None
    if saved.get("columns") != sorted(set(columns)) or len(saved["hashes"]) % 8:
        return None
    return np.isin(hashes, np.frombuffer(saved["hashes"], dtype="<u8"))


def dated_by_the_end_of_training(
    metadata: Dict[str, Any], date_column: Optional[str], row_dates: Optional[pd.Series], row_ids: np.ndarray
) -> Optional[np.ndarray]:
    """The same, for a model file from before rows were recorded: with a time-based
    split on the same date column, rows up to its last training date count as
    trained on. None when that isn't known."""
    ranges, recipe = metadata.get("date_ranges"), metadata.get("recipe")
    training = ranges.get("training") if isinstance(ranges, dict) else None
    data = recipe.get("data") if isinstance(recipe, dict) else None
    if row_dates is None or not isinstance(training, dict) or not isinstance(data, dict):
        return None
    if not date_column or data.get("date_column") != date_column or not training.get("end"):
        return None
    try:
        # Whole numbers such as 20260630 are read as moments in 1970, all alike.
        if pd.Timestamp(training["end"]).year <= 1970:
            return None
        # A row without a date can't be shown to be later.
        return ~(row_dates.reindex(row_ids) > pd.Timestamp(training["end"])).to_numpy(dtype=bool)
    except (TypeError, ValueError):
        return None
