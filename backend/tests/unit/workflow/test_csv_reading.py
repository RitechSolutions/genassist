"""Train Data Source reads a CSV's encoding, dates and decimal commas."""

import pandas as pd
import pytest

from app.core.exceptions.exception_classes import AppException
from app.modules.workflow.engine.nodes.ml import ml_utils
from app.modules.workflow.engine.nodes.ml.csv_reading import CsvReading
from app.modules.workflow.engine.nodes.ml.training_file_readers import (
    TrainingFileReader,
    read_training_file_preview,
)

AUTO = CsvReading("auto", "auto", "auto")


@pytest.fixture(autouse=True)
def _data_volume(tmp_path, monkeypatch):
    monkeypatch.setattr(ml_utils, "DATA_VOLUME", tmp_path / "volume")


async def _read(tmp_path, content, reading=AUTO, chunk_rows=1000, encoding="utf-8"):
    """The frame the next node gets, and the node's report."""
    path = tmp_path / "upload.csv"
    path.write_bytes(content if isinstance(content, bytes) else content.encode(encoding))
    reader = TrainingFileReader(path, chunk_rows, max_rows=10_000, csv_reading=reading)
    out, _, _, _ = await ml_utils.stream_rows_to_csv(
        reader.chunks(), "thread", max_rows=10_000, max_bytes=10**8, source_kind="csv"
    )
    if reader.column_dtypes():
        ml_utils.write_dtypes_mapping_sidecar(out, reader.column_dtypes())
    return ml_utils.read_csv_with_dtypes(out, encoding="utf-8"), reader.csv_report


def _days(series):
    return series.dt.strftime("%Y-%m-%d").tolist()


class TestDates:
    @pytest.mark.asyncio
    async def test_day_first_dates_arrive_as_dates(self, tmp_path):
        df, report = await _read(tmp_path, "day,v\n03/04/2026,1\n15/04/2026,2\n")
        assert _days(df["day"]) == ["2026-04-03", "2026-04-15"]
        assert report["dates"] == [
            {"name": "day", "order": "day_first", "example": "03/04/2026", "unclear": False}
        ]

    @pytest.mark.asyncio
    async def test_month_first_dates_arrive_as_dates(self, tmp_path):
        df, report = await _read(tmp_path, "day\n03/04/2026\n04/15/2026\n")
        assert _days(df["day"]) == ["2026-03-04", "2026-04-15"]
        assert report["dates"][0]["order"] == "month_first"

    @pytest.mark.asyncio
    async def test_the_deciding_value_can_be_the_last_row(self, tmp_path):
        rows = "\n".join(["03/04/2026"] * 50 + ["15/04/2026"])
        df, _ = await _read(tmp_path, f"day\n{rows}\n", chunk_rows=10)
        assert _days(df["day"])[0] == "2026-04-03"

    @pytest.mark.asyncio
    async def test_unclear_dates_are_month_first_and_reported(self, tmp_path):
        df, report = await _read(tmp_path, "day\n03/04/2026\n05/06/2026\n")
        assert _days(df["day"]) == ["2026-03-04", "2026-05-06"]
        assert report["dates"][0]["unclear"] is True

    @pytest.mark.asyncio
    async def test_another_column_settles_unclear_dates(self, tmp_path):
        df, report = await _read(tmp_path, "a,b\n03/04/2026,15/04/2026\n05/06/2026,16/04/2026\n")
        assert _days(df["a"]) == ["2026-04-03", "2026-06-05"]
        assert not any(date["unclear"] for date in report["dates"])

    @pytest.mark.parametrize(("order", "first"), [("day_first", "2026-04-03"), ("month_first", "2026-03-04")])
    @pytest.mark.asyncio
    async def test_the_chosen_format_is_used(self, tmp_path, order, first):
        df, report = await _read(tmp_path, "day\n03/04/2026\n05/06/2026\n", CsvReading(date_order=order))
        assert _days(df["day"])[0] == first
        assert report["dates"][0]["unclear"] is False

    @pytest.mark.asyncio
    async def test_a_column_that_does_not_fit_the_chosen_format_stays_text(self, tmp_path):
        df, report = await _read(tmp_path, "day\n03/04/2026\n04/15/2026\n", CsvReading(date_order="day_first"))
        assert df["day"].tolist() == ["03/04/2026", "04/15/2026"]
        assert report["left_as_text"] == [{"name": "day", "kind": "date", "example": "04/15/2026"}]

    @pytest.mark.asyncio
    async def test_mixed_orders_in_one_column_stay_text(self, tmp_path):
        df, report = await _read(tmp_path, "day\n15/04/2026\n04/16/2026\n")
        assert df["day"].tolist() == ["15/04/2026", "04/16/2026"]
        assert report["left_as_text"][0]["name"] == "day"

    @pytest.mark.parametrize(
        ("values", "expected"),
        [
            (["2026-04-15", "2026-04-03"], ["2026-04-15 00:00:00", "2026-04-03 00:00:00"]),
            (["15.04.2026 14:30", "03.04.2026 00:00"], ["2026-04-15 14:30:00", "2026-04-03 00:00:00"]),
            (["04/15/26 2:30 PM", "04/03/26 9:05 AM"], ["2026-04-15 14:30:00", "2026-04-03 09:05:00"]),
            (["15-Apr-2026", "3 Apr 2026"], ["2026-04-15 00:00:00", "2026-04-03 00:00:00"]),
            (["2026-04-15T10:00:00.250", "2026-04-15T11:00:00"], ["2026-04-15 10:00:00.250000", "2026-04-15 11:00:00"]),
        ],
    )
    @pytest.mark.asyncio
    async def test_common_ways_of_writing_a_date(self, tmp_path, values, expected):
        df, _ = await _read(tmp_path, "day\n" + "\n".join(values) + "\n")
        assert [str(value) for value in df["day"]] == expected

    @pytest.mark.asyncio
    async def test_a_date_out_of_range_is_the_one_named(self, tmp_path):
        df, report = await _read(tmp_path, "day\n15/04/2026\n31/12/9999\n")
        assert df["day"].tolist() == ["15/04/2026", "31/12/9999"]
        assert report["left_as_text"][0]["example"] == "31/12/9999"

    @pytest.mark.asyncio
    async def test_offsets_are_read_in_utc(self, tmp_path):
        df, _ = await _read(tmp_path, "at\n2026-04-15T10:00:00+02:00\n2026-04-15T10:00:00Z\n")
        assert df["at"].tolist() == [pd.Timestamp("2026-04-15 08:00Z"), pd.Timestamp("2026-04-15 10:00Z")]

    @pytest.mark.asyncio
    async def test_missing_dates_stay_missing(self, tmp_path):
        df, _ = await _read(tmp_path, "day,v\n15/04/2026,1\n,2\nN/A,3\n")
        assert df["day"].isna().tolist() == [False, True, True]

    @pytest.mark.parametrize("values", [["1.2.10", "1.3.11"], ["10-11-12", "11-12-13"], ["8:00", "9:30"], ["20260415", "20260416"], ["31/02/2026", "15/04/2026"]])
    @pytest.mark.asyncio
    async def test_what_is_not_a_date_is_not_converted(self, tmp_path, values):
        df, report = await _read(tmp_path, "x\n" + "\n".join(values) + "\n")
        assert [str(value) for value in df["x"]] == values
        assert report["dates"] == []


class TestNumbers:
    @pytest.mark.parametrize("content", ["price;n\n1,5;2\n2,75;3\n", 'price,n\n"1,5",2\n"2,75",3\n'])
    @pytest.mark.asyncio
    async def test_decimal_commas_are_numbers(self, tmp_path, content):
        df, report = await _read(tmp_path, content)
        assert df["price"].tolist() == [1.5, 2.75]
        assert df["n"].tolist() == [2, 3]
        assert report["numbers"] == [{"name": "price", "sign": "comma", "example": "1,5"}]

    @pytest.mark.asyncio
    async def test_thousands_are_removed(self, tmp_path):
        df, _ = await _read(tmp_path, "a;b\n1.234,50;1 234,5\n-7,25;12,0\n")
        assert df["a"].tolist() == [1234.5, -7.25]
        assert df["b"].tolist() == [1234.5, 12.0]

    @pytest.mark.asyncio
    async def test_point_decimals_with_thousands(self, tmp_path):
        df, report = await _read(tmp_path, 'a\n"1,234.50"\n7.25\n')
        assert df["a"].tolist() == [1234.5, 7.25]
        assert report["numbers"][0]["sign"] == "point"

    @pytest.mark.asyncio
    async def test_an_unclear_comma_stays_text_and_is_reported(self, tmp_path):
        df, report = await _read(tmp_path, 'a\n"1,500"\n"2,250"\n')
        assert df["a"].tolist() == ["1,500", "2,250"]
        assert report["unclear_numbers"] == [{"name": "a", "example": "1,500"}]

    @pytest.mark.parametrize(("sign", "expected"), [("comma", [1.5, 2.25]), ("point", [1500, 2250])])
    @pytest.mark.asyncio
    async def test_the_chosen_sign_is_used(self, tmp_path, sign, expected):
        df, _ = await _read(tmp_path, 'a\n"1,500"\n"2,250"\n', CsvReading(decimal_sign=sign))
        assert df["a"].tolist() == expected

    @pytest.mark.asyncio
    async def test_another_column_settles_an_unclear_one(self, tmp_path):
        df, _ = await _read(tmp_path, "a;b\n1,500;2,5\n2,250;3,5\n")
        assert df["a"].tolist() == [1.5, 2.25]

    @pytest.mark.asyncio
    async def test_a_plain_number_is_not_multiplied_because_of_another_column(self, tmp_path):
        content = 'weight,rooms,total\n1.500,"1,2",1.234.567\n2.250,"3,4",2.345.678\n'
        df, report = await _read(tmp_path, content)
        assert df["weight"].tolist() == [1.5, 2.25]
        assert df["total"].tolist() == [1234567, 2345678]
        assert report["unclear_numbers"] == [{"name": "weight", "example": "1.500"}]
        df, _ = await _read(tmp_path, content, CsvReading(decimal_sign="comma"))
        assert df["weight"].tolist() == [1500, 2250]

    @pytest.mark.asyncio
    async def test_thousands_next_to_small_numbers(self, tmp_path):
        content = "pop;big;gap\n1.500;1.234.567;1 500\n250;250;250\n12.000;0;12 000\n"
        df, report = await _read(tmp_path, content, CsvReading(decimal_sign="comma"))
        assert df["pop"].tolist() == [1500, 250, 12000]
        assert df["big"].tolist() == [1234567, 250, 0]
        assert report["unclear_numbers"] == [{"name": "gap", "example": "1 500"}]
        df, report = await _read(tmp_path, content.replace("gap", "gap;x").replace("0\n", "0;1,5\n"))
        assert {"name": "pop", "example": "1.500"} in report["unclear_numbers"]
        assert df["pop"].tolist() == [1.5, 250, 12]

    @pytest.mark.parametrize(("first", "then"), [("2.75", '"1,5"'), ('"1,5"', "2.75"), ("1 234", '"1,234.5"')])
    @pytest.mark.asyncio
    async def test_a_style_that_changes_between_blocks_stays_text(self, tmp_path, first, then):
        rows = [first] * 10 + [then] * 10
        df, _ = await _read(tmp_path, "a,b\n" + "".join(f"{row},x\n" for row in rows), chunk_rows=10)
        assert df["a"].astype(str).iloc[-1] == then.strip('"')

    @pytest.mark.asyncio
    async def test_a_point_decimal_column_keeps_point_groups_as_they_are(self, tmp_path):
        """2.75 shows the file also uses a decimal point, so 1.500 stays 1.5."""
        df, _ = await _read(tmp_path, "tags;b;c\n1,2;2.75;1.500\n3,4;3.25;2.250\n")
        assert df["b"].tolist() == [2.75, 3.25]
        assert df["c"].tolist() == [1.5, 2.25]

    @pytest.mark.asyncio
    async def test_codes_and_text_are_left_alone(self, tmp_path):
        content = "id;phone;name;price;day\n00123;123 456;a, b;1,5;15/04/2026\n00456;234 567;c;2,5;16/04/2026\n"
        df, _ = await _read(tmp_path, content)
        assert df["id"].tolist() == ["00123", "00456"]
        assert df["phone"].tolist() == ["123 456", "234 567"]
        assert df["name"].tolist() == ["a, b", "c"]

    @pytest.mark.asyncio
    async def test_one_bad_value_keeps_the_column_and_names_it(self, tmp_path):
        df, report = await _read(tmp_path, "a;b\n1,5;x\n2,5;x\nabout 3;x\n")
        assert df["a"].tolist() == ["1,5", "2,5", "about 3"]
        assert report["left_as_text"] == [{"name": "a", "kind": "number", "example": "about 3"}]


@pytest.mark.parametrize("separator", [",", ";", "\t", "|"])
@pytest.mark.asyncio
async def test_the_separator_comes_from_the_header(tmp_path, separator):
    rows = [["day", "a", "b"], ["15/04/2026", '"1,5"', '"2,5"'], ["16/04/2026", '"3,5"', '"4,5"']]
    df, _ = await _read(tmp_path, "\n".join(separator.join(row) for row in rows) + "\n")
    assert list(df.columns) == ["day", "a", "b"]
    assert df["b"].tolist() == [2.5, 4.5]


@pytest.mark.asyncio
async def test_a_space_separated_file_is_still_split(tmp_path):
    df, _ = await _read(tmp_path, "a b\n1 2\n3 4\n")
    assert df.to_dict("list") == {"a": [1, 3], "b": [2, 4]}


@pytest.mark.asyncio
async def test_codes_with_a_missing_value_keep_their_zeros_next_to_dates(tmp_path):
    df, _ = await _read(tmp_path, "zip,day\n02134,15/04/2026\nN/A,16/04/2026\n00501,17/04/2026\n")
    assert df["zip"].dropna().tolist() == ["02134", "00501"]


class TestEncoding:
    TEXT = "city,n\nKöln,2\nMünchen,3\n"

    @pytest.mark.parametrize(
        ("codec", "name"),
        [
            ("utf-8", "utf-8"),
            ("utf-8-sig", "utf-8"),
            ("cp1252", "windows-1252"),
            ("utf-16", "utf-16"),
            ("utf-16-le", "utf-16"),
            ("utf-16-be", "utf-16"),
        ],
    )
    @pytest.mark.asyncio
    async def test_encodings_are_detected(self, tmp_path, codec, name):
        df, report = await _read(tmp_path, self.TEXT, encoding=codec)
        assert list(df.columns) == ["city", "n"]
        assert df["city"].tolist() == ["Köln", "München"]
        assert (report["encoding"], report["encoding_detected"]) == (name, True)

    @pytest.mark.asyncio
    async def test_the_chosen_encoding_is_used(self, tmp_path):
        df, report = await _read(tmp_path, "city\nŁódź\n", CsvReading(encoding="windows-1250"), encoding="cp1250")
        assert df["city"].tolist() == ["Łódź"]
        assert report["encoding_detected"] is False

    @pytest.mark.asyncio
    async def test_a_late_accent_is_still_found(self, tmp_path):
        content = ("city\n" + "Berlin\n" * 2000 + "Köln\n").encode("cp1252")
        df, _ = await _read(tmp_path, content)
        assert df["city"].iloc[-1] == "Köln"

    @pytest.mark.asyncio
    async def test_an_unrecognised_file_says_what_to_do(self, tmp_path):
        with pytest.raises(AppException) as error:
            await _read(tmp_path, b"a,b\n\x81\x8d,1\n")
        assert "Choose its encoding" in error.value.error_detail

    @pytest.mark.parametrize(("encoding", "content"), [("utf-8", b"K\xf6ln\n"), ("utf-16", b"abc\n1\n")])
    @pytest.mark.asyncio
    async def test_a_wrong_choice_says_what_to_do(self, tmp_path, encoding, content):
        with pytest.raises(AppException) as error:
            await _read(tmp_path, content, CsvReading(encoding=encoding))
        assert "Choose another encoding" in error.value.error_detail


class TestSavedNodes:
    """A node without the settings reads a CSV exactly as before."""

    @pytest.mark.asyncio
    async def test_nothing_is_converted(self, tmp_path):
        df, report = await _read(tmp_path, "day;price\n15/04/2026;1,5\n16/04/2026;2,5\n", CsvReading())
        assert df["day"].tolist() == ["15/04/2026", "16/04/2026"]
        assert df["price"].tolist() == ["1,5", "2,5"]
        assert report is None

    @pytest.mark.asyncio
    async def test_another_encoding_is_still_refused_with_the_same_message(self, tmp_path):
        with pytest.raises(AppException) as error:
            await _read(tmp_path, "Köln\n", CsvReading(), encoding="cp1252")
        assert error.value.error_detail == (
            "The uploaded CSV could not be decoded as UTF-8. Save it with UTF-8 encoding and upload it again."
        )

    def test_settings_come_from_the_node(self):
        assert not CsvReading.from_config({"csvFileId": "x", "csvEncoding": ""}).is_set
        config = {"csvEncoding": "auto", "csvDateOrder": "day_first", "csvDecimalSign": "comma"}
        assert CsvReading.from_config(config) == CsvReading("auto", "day_first", "comma")

    @pytest.mark.parametrize("key", ["csvEncoding", "csvDateOrder", "csvDecimalSign"])
    def test_an_unknown_setting_is_refused(self, key):
        with pytest.raises(AppException) as error:
            CsvReading.from_config({key: "nope"})
        assert "'nope' isn't supported" in error.value.error_detail


@pytest.mark.asyncio
async def test_the_preview_shows_what_the_next_node_gets(tmp_path):
    path = tmp_path / "upload.csv"
    path.write_text("id;day;price\n007;03/04/2026;1,5\n008;15/04/2026;2,5\n")
    frame, total, truncated = await read_training_file_preview(path, 100, csv_reading=AUTO)
    assert (total, truncated) == (2, False)
    assert frame["id"].tolist() == ["007", "008"]
    assert _days(frame["day"]) == ["2026-04-03", "2026-04-15"]
    assert frame["price"].tolist() == [1.5, 2.5]
    assert frame.attrs["csv_report"]["encoding"] == "utf-8"


@pytest.mark.asyncio
async def test_a_long_preview_decides_from_the_rows_it_shows(tmp_path):
    path = tmp_path / "upload.csv"
    path.write_text("price;n\n" + "1,5;1\n" * 25 + "x;1\n")
    frame, _, truncated = await read_training_file_preview(path, 20, csv_reading=AUTO)
    assert truncated is True
    assert frame["price"].tolist() == [1.5] * 20


@pytest.mark.asyncio
async def test_the_written_order_travels_with_the_column(tmp_path):
    df, _ = await _read(tmp_path, "d,m,iso\n15/04/2026,04/15/2026,2026-04-15\n")
    assert ml_utils.date_orders(df) == {"d": "day_first", "m": "month_first"}
    unclear, _ = await _read(tmp_path, "d\n03/04/2026\n")
    assert ml_utils.date_orders(unclear) == {"d": "unclear_order"}
    chosen, _ = await _read(tmp_path, "d\n03/04/2026\n", CsvReading(date_order="month_first"))
    assert ml_utils.date_orders(chosen) == {"d": "month_first"}


@pytest.mark.asyncio
async def test_preprocessing_keeps_the_written_order(tmp_path):
    df, _ = await _read(tmp_path, "d,iso\n15/04/2026,2026-04-15\n")
    orders = ml_utils.date_orders(df)
    after = df.rename(columns={"d": "visit"}).assign(text="x", n=1)
    out = tmp_path / "next.csv"
    after.to_csv(out, index=False)
    ml_utils.write_dtypes_mapping_sidecar(out, ml_utils.dtypes_keeping_date_order(after, orders, df.columns))
    saved = ml_utils.date_orders(ml_utils.read_csv_with_dtypes(out))
    assert saved["visit"] == "day_first"
    assert "iso" not in saved and "n" not in saved
    both = ml_utils.dtypes_keeping_date_order(after, {"d": "day_first", "m": "month_first"}, ["d", "m"])
    assert both["visit"] == "datetime64[ns]; unclear_order"
    assert ml_utils.dtypes_keeping_date_order(after, {}, df.columns)["visit"] == "datetime64[ns]"
