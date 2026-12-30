"""
Training data passed between nodes as Parquet, which keeps the column types.

A CSV has no types, so the next node guesses them again: a query's dates came
back as text and a text code "7" as a number. With the ML redesign switch on,
Train Data Source and Data Preprocessing write Parquet instead.

Rows are first written to a CSV as before, so they are still streamed and the
row, size and time limits mean the same. Only the whole extract shows a
column's type (its first values can all be missing), so the CSV is then turned
into Parquet in chunks and removed.

An empty text is a missing value, as it always was in a CSV. Text such as "NA"
stays text when the source has types; an uploaded CSV has none, so it is read
as before.
"""

import json
import logging
import re
import threading
from pathlib import Path
from typing import Any, Collection, Dict, Iterator, List, Mapping, Optional, Sequence

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from app.core.config.settings import settings
from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException
from app.modules.workflow.engine.nodes.ml import ml_utils

logger = logging.getLogger(__name__)

PARQUET_SUFFIX = ".parquet"
CHUNK_ROWS = 50_000
_NUMBER_DTYPES = ("Int64", "UInt64", "float64")
# Reading: rows at a time, and how much more room data takes than in a CSV.
_READ_ROWS = 10_000
_MEMORY_PER_CSV_BYTE = 4
_DATE_ORDERS_KEY = b"genassist.date_orders"
_LOOSE_BOOLEANS_KEY = b"genassist.loose_booleans"


class Cancelled(Exception):
    """The caller stopped waiting (a timeout), so the output is not wanted."""


def _stop_if(cancelled: Optional[threading.Event]) -> None:
    if cancelled is not None and cancelled.is_set():
        raise Cancelled()


def is_parquet(path: Any) -> bool:
    return str(path or "").lower().endswith(PARQUET_SUFFIX)


async def writes_parquet() -> bool:
    """Whether the training nodes write Parquet: with the ML redesign switch on."""
    from app.modules.workflow.engine.nodes.ml import train_model_node

    return await train_model_node._ml_redesign_on()


def script_hint(code: Any, values: Any) -> str:
    """What to change in a failed script that opens a node's output as a CSV, or ""."""
    if not re.search(r"\bread_csv\b|\bcsv\.(?:reader|DictReader)\b|\bopen\(", str(code or "")):
        return ""
    if PARQUET_SUFFIX not in str(values or "").lower() and PARQUET_SUFFIX not in str(code).lower():
        return ""
    return (
        " The training nodes now write Parquet files, not CSV: use params[\"df\"] where the step "
        "receives it, or pd.read_parquet instead of pd.read_csv."
    )


# -- Types -----------------------------------------------------------------


def _split_dtype(saved: str) -> tuple[str, str]:
    """A saved type and its date order, see ml_utils.date_dtype."""
    dtype, _, order = saved.partition("; ")
    return dtype, order


def _csv_kind(series: pd.Series) -> str:
    if series.isna().all():
        return "empty"
    if series.dtype == bool or (series.dtype == object and _only_booleans(series)):
        return "bool"
    if series.dtype == np.int64:
        return "int" if series.min() >= 0 else "negative_int"
    if series.dtype == np.uint64:  # whole numbers too large for int64
        return "unsigned_int"
    return "float" if pd.api.types.is_numeric_dtype(series.dtype) else "text"


def infer_csv_dtypes(
    path: Any, known: Mapping[str, str], cancelled: Optional[threading.Event] = None
) -> Dict[str, str]:
    """The types the next node would guess for a CSV with no types of its own.

    known holds the ones already decided (converted dates, zero-padded codes).
    The file is read in chunks; a column takes one type for all of them.
    """
    codes = ml_utils.CodeColumnScan()
    kinds: Dict[str, set] = {}
    missing: set = set()
    with pd.read_csv(path, dtype=str, chunksize=CHUNK_ROWS, encoding="utf-8") as chunks:
        for chunk in chunks:
            _stop_if(cancelled)
            codes.add(chunk)
    text = {column: str for column in [*known, *codes.columns()]}
    with pd.read_csv(path, dtype=text, chunksize=CHUNK_ROWS, encoding="utf-8", low_memory=False) as chunks:
        for chunk in chunks:
            _stop_if(cancelled)
            for column in chunk.columns:
                series = chunk[column]
                kinds.setdefault(column, set()).add(_csv_kind(series))
                if series.isna().any():
                    missing.add(column)

    dtypes: Dict[str, str] = {}
    for column, found in kinds.items():
        found = found - {"empty"}
        if column in known:
            dtypes[column] = known[column]
        elif column in text:
            dtypes[column] = "object"
        elif found == {"bool"}:
            dtypes[column] = "boolean" if column in missing else "bool"
        elif found and found <= {"int", "negative_int"} and column not in missing:
            dtypes[column] = "int64"
        elif found and found <= {"int", "unsigned_int"} and column not in missing:
            dtypes[column] = "uint64"
        elif found <= {"int", "negative_int", "unsigned_int", "float"}:
            dtypes[column] = "float64"  # also a column with no values
        else:
            dtypes[column] = "object"
    return dtypes


def _dates(text: pd.Series, dtype: str) -> pd.Series:
    """Year-first text as dates of exactly this type."""
    if "[us" in dtype:
        # Dates such as 9999-12-31 don't fit nanoseconds.
        return pd.Series(np.array(text.fillna("NaT"), dtype="datetime64[us]"), index=text.index)
    return pd.to_datetime(text, format="ISO8601", utc="UTC" in dtype)


def _typed(chunk: pd.DataFrame, dtypes: Mapping[str, str]) -> pd.DataFrame:
    for column, dtype in dtypes.items():
        if dtype.startswith("datetime64"):
            chunk[column] = _dates(chunk[column], dtype)
        elif dtype == "category":
            chunk[column] = chunk[column].astype("category")
    return chunk


# -- Writing ---------------------------------------------------------------


def _schema(frame: pd.DataFrame, date_orders: Mapping[str, str], loose_booleans: Sequence[str]) -> pa.Schema:
    """The file's columns, with text as text even when a chunk has none."""
    fields = []
    for column in frame.columns:
        dtype = frame[column].dtype
        if isinstance(dtype, pd.CategoricalDtype):
            fields.append(pa.field(column, pa.dictionary(pa.int32(), pa.string())))
        elif pd.api.types.is_object_dtype(dtype):
            fields.append(pa.field(column, pa.string()))
        else:
            fields.append(pa.field(column, pa.array(frame[column].iloc[:0], from_pandas=True).type))
    empty = pa.Table.from_pandas(frame.iloc[:0], schema=pa.schema(fields), preserve_index=False)
    metadata = dict(empty.schema.metadata or {})
    if date_orders:
        metadata[_DATE_ORDERS_KEY] = json.dumps(dict(date_orders)).encode()
    if loose_booleans:
        metadata[_LOOSE_BOOLEANS_KEY] = json.dumps(list(loose_booleans)).encode()
    return empty.schema.with_metadata(metadata)


def _write(frames: Iterator[pd.DataFrame], path: Path, date_orders: Mapping[str, str],
           cancelled: Optional[threading.Event] = None, loose_booleans: Sequence[str] = ()) -> None:
    """Write beside the destination, then move it in, so readers never see half a file."""
    partial = path.with_name(f".{path.name}.part")
    writer = None
    try:
        for frame in frames:
            _stop_if(cancelled)
            if writer is None:
                schema = _schema(frame, date_orders, loose_booleans)
                writer = pq.ParquetWriter(partial, schema)
            writer.write_table(pa.Table.from_pandas(frame, schema=schema, preserve_index=False))
        if writer is None:
            raise ValueError("no data to write")
        writer.close()
        writer = None
        _stop_if(cancelled)
        partial.replace(path)
    finally:
        if writer is not None:
            writer.close()
        partial.unlink(missing_ok=True)


def csv_to_parquet(
    csv_path: Any,
    columns: Sequence[str],
    dtypes: Mapping[str, str],
    *,
    has_types: bool,
    cancelled: Optional[threading.Event] = None,
) -> str:
    """Turn a node's streamed CSV into Parquet beside it and remove the CSV.

    has_types: the source has types of its own and dtypes names all of them.
    Otherwise (an uploaded CSV) the ones not in dtypes are worked out from it.
    """
    source = Path(csv_path)
    target = source.with_suffix(PARQUET_SUFFIX)
    try:
        if not columns:
            pq.write_table(pa.table({}), target)
            return str(target)
        # pandas renames a blank header; the types follow their column by position.
        header = pd.read_csv(source, nrows=0, encoding="utf-8").columns
        saved = {name: dtypes[column] for name, column in zip(header, columns) if column in dtypes}
        if not has_types:
            saved = infer_csv_dtypes(source, saved, cancelled)
        orders = {column: order for column, (_, order) in _split_all(saved).items() if order}
        plain = {column: dtype for column, (dtype, _) in _split_all(saved).items()}
        as_read = {
            column: str if dtype in ("object", "category") or dtype.startswith("datetime64") else dtype
            for column, dtype in plain.items()
        }
        options: Dict[str, Any] = {}
        if has_types:
            options = {
                "keep_default_na": False,
                # A database number can be NaN; in a text column that is a word.
                "na_values": {c: ["", "NaN"] if t in _NUMBER_DTYPES else [""] for c, t in plain.items()},
                "float_precision": "round_trip",
            }

        def frames() -> Iterator[pd.DataFrame]:
            with pd.read_csv(source, dtype=as_read, chunksize=CHUNK_ROWS, encoding="utf-8", **options) as chunks:
                for chunk in chunks:
                    yield _typed(chunk, plain)

        # Without types of its own, such a column was read as true/false among
        # missing values, not as a column of a type.
        loose = [] if has_types else [c for c, dtype in plain.items() if dtype == "boolean"]
        _write(frames(), target, orders, cancelled, loose)
        return str(target)
    finally:
        source.unlink(missing_ok=True)


def _split_all(dtypes: Mapping[str, str]) -> Dict[str, tuple[str, str]]:
    return {column: _split_dtype(saved) for column, saved in dtypes.items()}


# What a missing value turns into when a script makes a column text.
_MISSING_WORDS = ("nan", "None", "<NA>", "NaT")


def _as_text(values: pd.Series, words: Collection[str]) -> pd.Series:
    """Values as a CSV would show them. An empty text is a missing value, and so
    are the _MISSING_WORDS, except the ones in words."""
    text = values.astype(object).map(lambda v: v if isinstance(v, str) else str(v), na_action="ignore")
    missing = [word for word in _MISSING_WORDS if word not in words]
    return text.where(values.notna() & (text != "") & ~text.isin(missing), None)


def _is_text(kind: pa.DataType) -> bool:
    kind = kind.value_type if pa.types.is_dictionary(kind) else kind
    return pa.types.is_string(kind) or pa.types.is_large_string(kind)


def _words_in(source: Any, column: str) -> Collection[str]:
    """Which of the _MISSING_WORDS a column of the file a script read holds as
    real text; for a column the script named, any text column's. In a CSV they
    always mean a missing value."""
    if source is None or not is_parquet(source) or not Path(source).is_file():
        return ()
    with pq.ParquetFile(source) as file:
        schema = file.schema_arrow
        text = [field.name for field in schema if _is_text(field.type)]
        if column in schema.names:
            text = [name for name in text if name == column]
        found: set = set()
        for batch in file.iter_batches(columns=text) if text else ():
            for name in text:
                found.update(batch.to_pandas()[name].dropna().unique())
    return found.intersection(_MISSING_WORDS)


def _has_missing_words(values: pd.Series) -> bool:
    return bool(values.astype(object).isin(_MISSING_WORDS).any())


def _only_booleans(values: pd.Series) -> bool:
    return pd.api.types.infer_dtype(values, skipna=True) == "boolean"


_KEPT_KINDS = "iufbM"  # whole numbers, decimals, true/false and dates


def _storable(frame: pd.DataFrame, source: Any = None) -> tuple[pd.DataFrame, List[str]]:
    """The frame with every column Parquet can't hold as it is turned to text.

    One type per column: text, and what a script can return that has no
    column type (lists, mixed values, ranges), as it was written in a CSV.
    Also names the columns that hold true/false among missing values.
    """
    loose_booleans: List[str] = []
    frame = frame.reset_index(drop=True)
    frame.columns = [str(column) for column in frame.columns]
    frame = frame.loc[:, ~frame.columns.duplicated(keep="last")].copy()
    for column in frame.columns:
        series = frame[column]
        dtype = series.dtype
        if dtype == np.float16:
            frame[column] = series.astype("float64")
        elif getattr(dtype, "kind", "O") in _KEPT_KINDS and not isinstance(dtype, pd.CategoricalDtype):
            continue
        elif pd.api.types.is_object_dtype(dtype) and _only_booleans(series):
            frame[column] = series.astype("boolean")
            loose_booleans.append(column)
        else:
            text = _as_text(series, _words_in(source, column) if _has_missing_words(series) else ())
            keep = isinstance(dtype, (pd.CategoricalDtype, pd.StringDtype))
            frame[column] = text.astype("category" if isinstance(dtype, pd.CategoricalDtype) else dtype) if keep else text
    return frame, loose_booleans


def write_frame(frame: pd.DataFrame, path: Any, date_orders: Mapping[str, str], source: Any = None) -> str:
    """Save an already-typed frame, such as Data Preprocessing's result; source
    is the file its script read."""
    path = Path(path)
    if frame.shape[1] == 0:
        pq.write_table(pa.table({}), path)
        return str(path)
    frame, loose = _storable(frame, source)
    starts = range(0, max(len(frame), 1), CHUNK_ROWS)
    _write((frame.iloc[start:start + CHUNK_ROWS] for start in starts), path, date_orders, None, loose)
    return str(path)


# -- Reading ---------------------------------------------------------------


def _saved(metadata: Mapping[bytes, bytes], key: bytes, kind: type) -> Any:
    try:
        value = json.loads(metadata.get(key, b"null"))
    except ValueError:
        value = None
    return value if isinstance(value, kind) else kind()


def _batches(source: pq.ParquetFile, rows: int = CHUNK_ROWS) -> Iterator[pa.RecordBatch]:
    """The file's rows, as long as they fit in memory: a few megabytes of Parquet
    can hold gigabytes of repeated values. The limit is the extract's own; a
    number that takes two bytes in a CSV takes eight here."""
    limit = settings.ML_EXTRACT_MAX_BYTES * _MEMORY_PER_CSV_BYTE
    size = 0
    for batch in source.iter_batches(batch_size=min(rows, _READ_ROWS)):
        size += batch.nbytes
        if size > limit:
            raise AppException(
                error_key=ErrorKey.ML_EXTRACT_LIMIT_EXCEEDED,
                status_code=413,
                error_detail="The data is too large to read. Use fewer rows or columns.",
            )
        yield batch


def _frame(table: pa.Table) -> pd.DataFrame:
    for index, field in enumerate(table.schema):
        if pa.types.is_decimal(field.type):
            # Only in a file another program wrote: training needs a number.
            table = table.set_column(index, field.name, table.column(index).cast(pa.float64()))
    # pandas keeps an index in the file: one with a name is a column of the data,
    # and one without only numbers the rows.
    index_columns = [name for name in table.column_names if re.fullmatch(r"__index_level_\d+__", name)]
    metadata = dict(table.schema.metadata or {})
    written_by_pandas = _saved(metadata, b"pandas", dict)
    if written_by_pandas:
        written_by_pandas["index_columns"] = []
        table = table.replace_schema_metadata({**metadata, b"pandas": json.dumps(written_by_pandas).encode()})
    frame = table.drop_columns(index_columns).to_pandas(date_as_object=False)
    for column in _saved(metadata, _LOOSE_BOOLEANS_KEY, list):
        if column in frame.columns:
            values = frame[column].astype("boolean")
            frame[column] = values.astype(object).where(values.notna(), np.nan)
    orders = _saved(metadata, _DATE_ORDERS_KEY, dict)
    if orders:
        frame.attrs[ml_utils.DATE_ORDERS_ATTR] = orders
    return frame


def read_frame(path: Any, nrows: Optional[int] = None) -> pd.DataFrame:
    """A training Parquet file, with its types; nrows reads only the first rows."""
    with pq.ParquetFile(path) as source:
        if nrows is None:
            return _frame(pa.Table.from_batches(_batches(source), schema=source.schema_arrow))
        batches: List[pa.RecordBatch] = []
        rows = 0
        for batch in _batches(source, max(nrows, 1)):
            batches.append(batch.slice(0, nrows - rows))
            rows += len(batches[-1])
            if rows >= nrows:
                break
        return _frame(pa.Table.from_batches(batches, schema=source.schema_arrow))


def _with_times(source: pq.ParquetFile) -> List[str]:
    """The date columns with a time of day in any row. pandas leaves out the time
    where a whole chunk is at midnight, which would mix two formats in a file."""
    dates = [field.name for field in source.schema_arrow if pa.types.is_timestamp(field.type)]
    found: set = set()
    for batch in source.iter_batches(batch_size=CHUNK_ROWS, columns=dates) if dates else ():
        for column, values in batch.to_pandas(date_as_object=False).items():
            values = pd.to_datetime(values.dropna())
            if (values != values.dt.normalize()).any():
                found.add(column)
        if len(found) == len(dates):
            break
    return [column for column in dates if column in found]


def write_csv(path: Any, csv_path: Any) -> None:
    """A Parquet file as CSV, for a download, in chunks."""
    with pq.ParquetFile(path) as source, open(csv_path, "w", newline="", encoding="utf-8") as handle:
        timed = _with_times(source)
        _frame(source.schema_arrow.empty_table()).to_csv(handle, index=False)
        for batch in source.iter_batches(batch_size=CHUNK_ROWS):
            frame = _frame(pa.Table.from_batches([batch]))
            for column in timed:
                frame[column] = frame[column].map(lambda value: value.isoformat(sep=" "), na_action="ignore")
            frame.to_csv(handle, index=False, header=False)
