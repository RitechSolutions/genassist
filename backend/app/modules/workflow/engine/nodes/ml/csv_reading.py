"""
How Train Data Source reads an uploaded CSV: its encoding, dates and numbers.

A CSV holds only text, so "15/04/2026" and "1,5" reach the next node as text
unless something says how to read them. A node can carry three settings, each
once for the whole file:

- csvEncoding:    "auto" or one of ENCODINGS
- csvDateOrder:   "auto", "day_first" or "month_first"
- csvDecimalSign: "auto", "comma" (1.234,5) or "point" (1,234.5)

A setting that is missing keeps that part exactly as it was before the settings
existed (UTF-8 only, dates and comma numbers left as text), so saved workflows
don't change.

A column is converted only when every value in it fits. The file is read once to
decide (CsvScan) and once more to convert, so a value at the end of a large file
counts as much as one at the start and nothing is converted halfway.
"""

from __future__ import annotations

import codecs
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import pandas as pd
from pandas._libs.parsers import STR_NA_VALUES

from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException

AUTO = "auto"
DAY_FIRST = "day_first"
MONTH_FIRST = "month_first"
COMMA = "comma"
POINT = "point"

# Setting value -> (Python codec, name shown to the user). Keep in sync with
# frontend/src/views/AIAgents/Workflows/utils/csvReading.ts.
ENCODINGS: Dict[str, Tuple[str, str]] = {
    "utf-8": ("utf-8-sig", "UTF-8"),
    "utf-16": ("utf-16", "UTF-16"),
    "windows-1252": ("cp1252", "Windows-1252 (Western European)"),
    "windows-1250": ("cp1250", "Windows-1250 (Central European)"),
    "windows-1251": ("cp1251", "Windows-1251 (Cyrillic)"),
    "windows-1254": ("cp1254", "Windows-1254 (Turkish)"),
}
DATE_ORDERS = (AUTO, DAY_FIRST, MONTH_FIRST)
DECIMAL_SIGNS = (AUTO, COMMA, POINT)

_ENCODING_BLOCK_BYTES = 4 * 1024 * 1024
_ENCODING_SAMPLE_BYTES = 4096

# What pandas reads as a missing value; such a cell never decides a column.
_MISSING = frozenset(STR_NA_VALUES)

_TIME = r"(?:[T ]\s*\d{1,2}:\d{2}(?::\d{2}(?:[.,]\d{1,9})?)?(?:\s?[AaPp][Mm])?)?"
_OFFSET = r"(?:\s?(?:Z|[+-]\d{2}:?\d{2}))?"
_MONTH_NAME = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
# Day and month as numbers before the year. A two-digit year counts only with
# "/": 10-11-12 and 1.2.10 are as likely to be a code or a version.
_NUMERIC_DATE = re.compile(
    rf"^(?P<a>\d{{1,2}})(?P<sep>[/.\-])(?P<b>\d{{1,2}})(?P=sep)(?P<year>\d{{4}}|(?<=/)\d{{2}})(?P<rest>{_TIME}{_OFFSET})$"
)
_OTHER_DATE = re.compile(
    rf"^(?:\d{{4}}(?P<sep>[-/.])\d{{1,2}}(?P=sep)\d{{1,2}}{_TIME}{_OFFSET}"
    rf"|\d{{1,2}}[ -]{_MONTH_NAME},?[ -]\d{{4}}{_TIME}"
    rf"|{_MONTH_NAME} \d{{1,2}},? \d{{4}}{_TIME})$",
    re.IGNORECASE,
)

_COMMA_NUMBER = re.compile(r"^[+-]?(?:0|[1-9]\d*|[1-9]\d{0,2}(?:[. \u00a0\u202f]\d{3})+)(?:,\d+)?$")
_POINT_NUMBER = re.compile(r"^[+-]?(?:0|[1-9]\d*|[1-9]\d{0,2}(?:,\d{3})+)(?:\.\d+)?$")
_POINT_GROUPS = re.compile(r"^[+-]?[1-9]\d{0,2}(?:\.\d{3})+$")
_SPACE_GROUPS = re.compile(r"^[+-]?[1-9]\d{0,2}(?:[ \u00a0\u202f]\d{3})+$")

# A column that stays text is worth a note when at least this share of its
# values did look like dates (or numbers): the rest are probably typing errors.
_NOTE_SHARE = 0.5


@dataclass(frozen=True)
class CsvReading:
    """The three settings of one node; None keeps that part as it was."""

    encoding: Optional[str] = None
    date_order: Optional[str] = None
    decimal_sign: Optional[str] = None

    @classmethod
    def from_values(cls, encoding: Any = None, date_order: Any = None, decimal_sign: Any = None) -> "CsvReading":
        return cls(
            encoding=_one_of(encoding, (AUTO, *ENCODINGS), "Encoding"),
            date_order=_one_of(date_order, DATE_ORDERS, "Date format"),
            decimal_sign=_one_of(decimal_sign, DECIMAL_SIGNS, "Decimal sign"),
        )

    @classmethod
    def from_config(cls, config: Mapping[str, Any]) -> "CsvReading":
        return cls.from_values(
            config.get("csvEncoding"), config.get("csvDateOrder"), config.get("csvDecimalSign")
        )

    @property
    def is_set(self) -> bool:
        return any((self.encoding, self.date_order, self.decimal_sign))

    @property
    def converts_values(self) -> bool:
        return bool(self.date_order or self.decimal_sign)


def _one_of(value: Any, allowed: Sequence[str], label: str) -> Optional[str]:
    if value is None or value == "":
        return None
    if value not in allowed:
        raise AppException(
            error_key=ErrorKey.ML_EXTRACT_CONFIGURATION_INVALID,
            error_detail=f"{label} '{value}' isn't supported. Use one of: {', '.join(allowed)}.",
        )
    return value


# -- Encoding ---------------------------------------------------------------


def _encoding_error(detail: str) -> AppException:
    return AppException(error_key=ErrorKey.ML_EXTRACT_FILE_ENCODING_INVALID, error_detail=detail)


def unrecognised_encoding() -> AppException:
    return _encoding_error(
        "The CSV's encoding could not be recognised. Choose its encoding, or save the file as "
        "UTF-8 and upload it again."
    )


def wrong_encoding(encoding: str) -> AppException:
    name = ENCODINGS[encoding][1]
    return _encoding_error(
        f"The CSV could not be read as {name}. Choose another encoding, or save the file as "
        "UTF-8 and upload it again."
    )


def _decodes(path: Path, codec: str) -> bool:
    """Whether the whole file is valid in this codec, holding one block at a time."""
    decoder = codecs.getincrementaldecoder(codec)()
    try:
        with open(path, "rb") as handle:
            while block := handle.read(_ENCODING_BLOCK_BYTES):
                decoder.decode(block)
        decoder.decode(b"", final=True)
    except UnicodeError:
        return False
    return True


def detect_encoding(path: Any) -> Tuple[str, str]:
    """The file's encoding as (setting value, Python codec), read from its bytes.

    UTF-16 by its byte order mark, or by its zero bytes when it has none. Then
    UTF-8, which text in another encoding practically never satisfies by
    accident, checked over the whole file. Anything else is taken as
    Windows-1252, the usual spreadsheet export. That is a guess - Windows-1250
    text decodes too, with some wrong letters - so the dialog shows it.
    """
    path = Path(str(path))
    with open(path, "rb") as handle:
        sample = handle.read(_ENCODING_SAMPLE_BYTES)
    if sample.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        if _decodes(path, "utf-16"):
            return "utf-16", "utf-16"
        raise unrecognised_encoding()
    if b"\x00" in sample:
        # Mostly-Latin text in UTF-16 has a zero in every second byte.
        zeros = (sample[0::2].count(0), sample[1::2].count(0))
        codec = "utf-16-be" if zeros[0] > zeros[1] else "utf-16-le"
        if min(zeros) * 10 <= max(zeros) and max(zeros) * 4 >= len(sample) // 2 and _decodes(path, codec):
            return "utf-16", codec
        raise unrecognised_encoding()
    for name in ("utf-8", "windows-1252"):
        codec = ENCODINGS[name][0]
        if _decodes(path, codec):
            return name, codec
    raise unrecognised_encoding()


def resolve_encoding(path: Any, reading: CsvReading) -> Tuple[str, str]:
    """(setting value, codec) to open the file with."""
    if reading.encoding is None:
        return "utf-8", ENCODINGS["utf-8"][0]
    if reading.encoding == AUTO:
        return detect_encoding(path)
    codec = ENCODINGS[reading.encoding][0]
    if reading.encoding == "utf-16":
        with open(str(path), "rb") as handle:
            if not handle.read(2).startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
                # No byte order mark: the codec would assume this machine's order.
                try:
                    detected = detect_encoding(path)
                except AppException:
                    raise wrong_encoding("utf-16") from None
                if detected[0] != "utf-16":
                    raise wrong_encoding("utf-16")
                return detected
    return reading.encoding, codec


def header_delimiter(path: Any, codec: str) -> Optional[str]:
    """The separator used in the header line, or None to guess it from the rows.

    Guessing from the rows, as csv.Sniffer does, can pick the comma of "1,5" or
    the slash of "15/04/2026"; the header holds only names and separators.
    """
    try:
        with open(str(path), "r", encoding=codec, newline="") as handle:
            line = next((text for text in handle if text.strip()), "")
    except UnicodeError:
        return ","  # the read that follows reports the encoding
    line = re.sub(r'"[^"]*"', "", line)
    delimiter = max(",;\t|", key=line.count)
    # "a b" can be one name or two separated by a space; only the rows can tell.
    return None if " " in line.strip() and delimiter not in line else delimiter


# -- Dates ------------------------------------------------------------------


def _year_first(values: pd.Series, day_first: bool) -> pd.Series:
    """Numeric dates rewritten year first, so no parser has to guess their order."""

    def rewrite(match: "re.Match[str]") -> str:
        day, month = (match["a"], match["b"]) if day_first else (match["b"], match["a"])
        year = match["year"]
        if len(year) == 2:
            year = ("20" if int(year) < 69 else "19") + year
        return f"{year}-{int(month):02d}-{int(day):02d}{match['rest']}"

    return values.map(lambda text: _NUMERIC_DATE.sub(rewrite, text))


def _parse_dates(values: pd.Series, day_first: bool, utc: bool = False) -> pd.Series:
    """Values already known to be written as dates; an impossible one is NaT."""
    text = _year_first(values, day_first)
    parsed = pd.to_datetime(text, errors="coerce", format="ISO8601", utc=True)
    rest = parsed.isna()
    if rest.any():
        parsed[rest] = pd.to_datetime(text[rest], errors="coerce", format="mixed", utc=True)
    # Without an offset the clock time is kept as written.
    return parsed if utc else parsed.dt.tz_localize(None)


_HAS_OFFSET = re.compile(r":\d{2}(?:[.,]\d+)?\s?(?:Z|[+-]\d{2}:?\d{2})$")


@dataclass
class _DateColumn:
    alive: bool = True
    seen: bool = False
    # The first value that ruled an order out, by order.
    ruled_out: Dict[str, str] = field(default_factory=dict)
    numeric_example: Optional[str] = None
    has_time: bool = False
    has_fraction: bool = False
    has_offset: bool = False
    # A value that kept a nearly-all-dates column as text.
    misfit: Optional[str] = None
    order: Optional[str] = None
    unclear: bool = False

    def add(self, values: pd.Series) -> None:
        numeric = values.str.match(_NUMERIC_DATE)
        shaped = numeric | values.str.match(_OTHER_DATE)
        if not shaped.all():
            self._stop(values[~shaped].iloc[0], shaped.mean())
            return
        parsed = {}
        for order in (DAY_FIRST, MONTH_FIRST):
            # Without numeric dates both orders read the same.
            parsed[order] = (
                _parse_dates(values, order == DAY_FIRST) if numeric.any() or not parsed else parsed[DAY_FIRST]
            )
        in_neither = parsed[DAY_FIRST].isna() & parsed[MONTH_FIRST].isna()
        for order, dates in parsed.items():
            if dates.isna().any():
                self.ruled_out.setdefault(order, values[dates.isna()].iloc[0])
        if in_neither.any() or len(self.ruled_out) == 2:
            # An impossible date, or some day first and some month first.
            self._stop(values[in_neither].iloc[0] if in_neither.any() else self.ruled_out[MONTH_FIRST], 1.0)
            return
        self.seen = True
        if numeric.any() and self.numeric_example is None:
            self.numeric_example = values[numeric].iloc[0]
        good = next(dates for order, dates in parsed.items() if order not in self.ruled_out)
        self.has_offset = self.has_offset or bool(values.str.contains(_HAS_OFFSET).any())
        self.has_time = self.has_time or bool((good != good.dt.normalize()).any())
        self.has_fraction = self.has_fraction or bool((good.dt.microsecond != 0).any())

    def _stop(self, value: str, share: float) -> None:
        if self.seen or share >= _NOTE_SHARE:
            self.misfit = value
        self.alive = False

    @property
    def own_order(self) -> Optional[str]:
        """The order the column's own values settle, if any."""
        if not (self.alive and self.numeric_example) or not self.ruled_out:
            return None
        return MONTH_FIRST if DAY_FIRST in self.ruled_out else DAY_FIRST

    def convert(self, values: pd.Series) -> pd.Series:
        parsed = _parse_dates(values, self.order == DAY_FIRST, utc=self.has_offset)
        pattern = "%Y-%m-%d"
        if self.has_time:
            pattern += " %H:%M:%S.%f" if self.has_fraction else " %H:%M:%S"
        if self.has_offset:
            pattern = "%Y-%m-%d %H:%M:%S" + (".%f" if self.has_fraction else "") + "+00:00"
        return parsed.dt.strftime(pattern)


# -- Numbers ----------------------------------------------------------------


@dataclass
class _NumberColumn:
    alive: bool = True
    seen: bool = False
    fits_comma: bool = True
    fits_point: bool = True
    has_comma: bool = False
    # A value written in groups of three: "1.500", "1 500".
    point_group: Optional[str] = None
    space_group: Optional[str] = None
    example: Optional[str] = None
    misfit: Optional[str] = None
    sign: Optional[str] = None
    unclear: bool = False

    def add(self, values: pd.Series) -> None:
        comma = values.str.match(_COMMA_NUMBER)
        point = values.str.match(_POINT_NUMBER)
        fits_comma = self.fits_comma and bool(comma.all())
        fits_point = self.fits_point and bool(point.all())
        with_comma = values[values.str.contains(",", regex=False)]
        if not (fits_comma or fits_point):
            either = comma | point
            # Only a column that uses commas would have been converted.
            if (self.has_comma or not with_comma.empty) and (self.seen or either.mean() >= _NOTE_SHARE):
                # Every value may fit one form when an earlier block ruled it out.
                wrong = next(w for w in (~either, ~comma, ~point) if w.any())
                self.misfit = values[wrong].iloc[0]
            self.alive = False
            return
        self.fits_comma, self.fits_point = fits_comma, fits_point
        self.has_comma = self.has_comma or not with_comma.empty
        if self.example is None or (not with_comma.empty and "," not in self.example):
            self.example = (with_comma if not with_comma.empty else values).iloc[0]
        for name, pattern in (("point_group", _POINT_GROUPS), ("space_group", _SPACE_GROUPS)):
            grouped = values.str.match(pattern)
            if getattr(self, name) is None and grouped.any():
                setattr(self, name, values[grouped].iloc[0])
        self.seen = True

    @property
    def own_sign(self) -> Optional[str]:
        """The decimal sign the column's own values settle, if any."""
        if not (self.alive and self.seen) or self.fits_comma == self.fits_point:
            return None
        if self.fits_point:
            return POINT
        # "123 456" alone is a phone number or a code as easily as a number.
        return COMMA if self.has_comma else None

    def convert(self, values: pd.Series) -> pd.Series:
        if self.sign == COMMA:
            return values.str.replace(r"[. \u00a0\u202f]", "", regex=True).str.replace(",", ".", regex=False)
        return values.str.replace(",", "", regex=False)


# -- The scan ---------------------------------------------------------------


def _filled(column: Sequence[Any]) -> pd.Series:
    """The distinct values of a column that hold something, stripped."""
    values = {text for value in set(column) if value is not None and (text := value.strip()) not in _MISSING}
    return pd.Series(sorted(values), dtype=object)


def without_missing(rows: Sequence[Tuple[Any, ...]], columns: Sequence[str]) -> pd.DataFrame:
    """The rows as text, with "N/A" and the like empty, as read_csv will read them."""
    frame = pd.DataFrame(rows, columns=columns, dtype=object)
    return frame.mask(frame.isin(_MISSING), None)


@dataclass
class CsvScan:
    """Reads every row once and decides how each column is converted."""

    reading: CsvReading
    columns: List[str] = field(default_factory=list)
    dates: Dict[str, _DateColumn] = field(default_factory=dict)
    numbers: Dict[str, _NumberColumn] = field(default_factory=dict)

    def set_columns(self, columns: Sequence[str]) -> None:
        self.columns = list(columns)
        if self.reading.date_order:
            self.dates = {column: _DateColumn() for column in columns}
        if self.reading.decimal_sign:
            self.numbers = {column: _NumberColumn() for column in columns}

    def add(self, rows: Sequence[Tuple[Any, ...]]) -> None:
        if not rows:
            return
        for column, cells in zip(self.columns, zip(*rows)):
            trackers = [t[column] for t in (self.dates, self.numbers) if column in t and t[column].alive]
            if not trackers:
                continue
            values = _filled(cells)
            if not values.empty:
                for tracker in trackers:
                    tracker.add(values)

    def finish(self) -> None:
        """Settle every column, once all rows were added."""
        wanted = self.reading.date_order
        found = {tracker.own_order for tracker in self.dates.values()} - {None}
        for tracker in self.dates.values():
            if not (tracker.alive and tracker.seen):
                continue
            if tracker.numeric_example is None:
                tracker.order = MONTH_FIRST  # no day/month order to get wrong
            elif wanted == AUTO:
                # The column's own dates, else what the file's other columns
                # show, else month first; Date-Time Features then still asks
                # for the order instead of training on a guess.
                tracker.order = tracker.own_order or (next(iter(found)) if len(found) == 1 else MONTH_FIRST)
                tracker.unclear = tracker.own_order is None and len(found) != 1
            elif wanted not in tracker.ruled_out:
                tracker.order = wanted
            else:
                tracker.misfit = tracker.ruled_out[wanted]

        wanted = self.reading.decimal_sign
        found = {tracker.own_sign for tracker in self.numbers.values()} - {None}
        for tracker in self.numbers.values():
            if not (tracker.alive and tracker.seen):
                continue
            if wanted == AUTO:
                sign = tracker.own_sign or (next(iter(found)) if len(found) == 1 else None)
            else:
                sign = wanted
            if sign is None:
                tracker.unclear = tracker.has_comma
            elif not (tracker.fits_comma if sign == COMMA else tracker.fits_point):
                tracker.misfit = tracker.example if tracker.has_comma else None
            elif tracker.has_comma:
                tracker.sign = sign
            elif sign == COMMA and tracker.space_group:
                # "123 456" is a phone number or a code as easily as a number.
                tracker.unclear, tracker.example = True, tracker.space_group
            elif sign == COMMA and tracker.point_group:
                # "1.500" is a number already; don't multiply it by 1000 because
                # another column has commas. "1.234.567" can only be thousands.
                tracker.example = tracker.point_group
                if wanted == AUTO and tracker.fits_point:
                    tracker.unclear = True
                else:
                    tracker.sign = sign

    def convert(self, rows: Sequence[Tuple[Any, ...]]) -> List[Tuple[Any, ...]]:
        """The rows with every settled column written as ISO dates and plain numbers."""
        converters = {
            index: tracker
            for index, column in enumerate(self.columns)
            for tracker in [self._converter(column)]
            if tracker is not None
        }
        if not rows or not converters:
            return list(rows)
        cells = list(zip(*rows))
        for index, tracker in converters.items():
            values = _filled(cells[index])
            converted = dict(zip(values, tracker.convert(values))) if not values.empty else {}
            cells[index] = tuple(None if v is None else converted.get(v.strip()) for v in cells[index])
        return list(zip(*cells))

    def _converter(self, column: str) -> Any:
        dates, numbers = self.dates.get(column), self.numbers.get(column)
        if dates is not None and dates.order:
            return dates
        return numbers if numbers is not None and numbers.sign else None

    def date_dtypes(self) -> Dict[str, str]:
        """The converted date columns' types, as saved next to the output CSV."""
        from app.modules.workflow.engine.nodes.ml import ml_utils

        return {
            column: ml_utils.date_dtype(
                "datetime64[ns, UTC]" if tracker.has_offset else "datetime64[ns]",
                ml_utils.UNCLEAR_DATES if tracker.unclear else tracker.order if tracker.numeric_example else None,
            )
            for column, tracker in self.dates.items()
            if tracker.order
        }

    def report(self) -> Dict[str, Any]:
        """What was converted and what wasn't, for the dialog and the run's output."""
        return {
            "dates": [
                {
                    "name": name,
                    "order": t.order if t.numeric_example else None,
                    "example": t.numeric_example,
                    "unclear": t.unclear,
                }
                for name, t in self.dates.items()
                if t.order
            ],
            "numbers": [
                {"name": name, "sign": t.sign, "example": t.example} for name, t in self.numbers.items() if t.sign
            ],
            "unclear_numbers": [
                {"name": name, "example": t.example} for name, t in self.numbers.items() if t.unclear
            ],
            "left_as_text": [
                {"name": name, "kind": kind, "example": t.misfit}
                for kind, trackers in (("date", self.dates), ("number", self.numbers))
                for name, t in trackers.items()
                if t.misfit is not None
            ],
        }
