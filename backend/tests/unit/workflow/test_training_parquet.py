"""Training data passed between nodes as Parquet keeps its column types."""

import asyncio
import datetime as dt
import decimal
import threading
import time
from unittest.mock import AsyncMock, Mock

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from app.core.config.settings import settings
from app.core.exceptions.exception_classes import AppException
from app.modules.workflow.engine.nodes.ml import (
    ml_utils,
    train_data_source_node,
    training_data_storage,
    training_parquet,
)
from app.modules.workflow.engine.nodes.ml.train_data_source_node import TrainDataSourceNode
from app.modules.workflow.engine.nodes.ml.train_preprocess_node import TrainPreprocessNode
from app.modules.workflow.engine.workflow_state import WorkflowState

D = decimal.Decimal
UTC = dt.timezone.utc

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _volume(tmp_path, monkeypatch):
    monkeypatch.setattr(ml_utils, "DATA_VOLUME", tmp_path)
    monkeypatch.setattr(ml_utils, "extra_csv_directories", AsyncMock(return_value=[]))
    monkeypatch.setattr(training_data_storage, "save_training_data", AsyncMock())
    monkeypatch.setattr(training_data_storage, "fetch_training_data", AsyncMock())
    monkeypatch.setattr(training_parquet, "writes_parquet", AsyncMock(return_value=True))


def _node(node_class, node_type):
    config = {"id": "n", "type": node_type, "data": {}}
    state = WorkflowState(
        workflow={"nodes": [config], "source_edges": {}, "target_edges": {}}, initial_values={}, thread_id="t"
    )
    state.start_node_execution("n")
    return node_class("n", config, state)


async def _query(monkeypatch, columns, *chunks, **config):
    async def stream_query(*_args, **_kwargs):
        yield columns, []
        for rows in chunks:
            yield columns, rows

    manager = Mock()
    manager.get_db_type.return_value = "postgresql"
    manager.stream_query = Mock(side_effect=stream_query)
    node = _node(TrainDataSourceNode, "trainDataSourceNode")
    monkeypatch.setattr(node, "_get_database_manager", AsyncMock(return_value=manager))
    return await node.process(
        {"sourceType": "datasource", "dataSourceId": "d", "query": "SELECT * FROM t", **config}
    )


async def _upload(tmp_path, name, write, **config):
    path = tmp_path / name
    write(path)
    return await _node(TrainDataSourceNode, "trainDataSourceNode").process(
        {"sourceType": "csv", "csvFilePath": str(path), "csvFileName": name, **config}
    )


def _load(output) -> pd.DataFrame:
    return ml_utils.load_csv_file(output["data_path"], "t")


async def test_a_query_keeps_the_types_the_database_gave_it(monkeypatch, tmp_path):
    columns = ["day", "at", "code", "active", "visits", "price", "total", "note"]
    first = [(dt.date(2026, 4, 3), dt.datetime(2026, 4, 3, 9, 30), "7", True, None, D("1.50"), D("5"), None)]
    second = [
        (dt.date(2026, 4, 15), None, "12", None, 3, None, D("7"), "NA"),
        (None, dt.datetime(2026, 4, 5), "08", False, 9007199254740993, D("NaN"), D("9"), ""),
    ]
    output = await _query(monkeypatch, columns, first, second)

    assert output["data_path"].endswith(".parquet")
    df = _load(output)
    assert {c: str(t) for c, t in df.dtypes.items()} == {
        "day": "datetime64[ns]", "at": "datetime64[ns]", "code": "object", "active": "boolean",
        "visits": "Int64", "price": "float64", "total": "Int64", "note": "object",
    }
    assert df["code"].tolist() == ["7", "12", "08"]
    # A float would have made this 9007199254740992.
    assert df["visits"].iloc[2] == 9007199254740993
    assert df["price"].iloc[0] == 1.5 and df["price"].isna().tolist() == [False, True, True]
    assert df["note"].isna().tolist() == [True, False, True]
    # Only the Parquet file is left.
    assert [p.suffix for p in (tmp_path / "train" / "t").iterdir()] == [".parquet"]


async def test_a_csv_is_still_written_with_the_switch_off(monkeypatch, tmp_path):
    monkeypatch.setattr(training_parquet, "writes_parquet", AsyncMock(return_value=False))
    output = await _query(monkeypatch, ["day", "code"], [(dt.date(2026, 4, 3), "7")])
    path = tmp_path / "train" / output["data_path"]
    assert path.read_text() == "day,code\n2026-04-03,7\n"
    assert len(list(path.parent.iterdir())) == 1
    df = _load(output)
    assert df["code"].tolist() == [7] and df["day"].tolist() == ["2026-04-03"]


@pytest.mark.parametrize(
    "values, dtype, shown",
    [
        ([dt.date(9999, 12, 31), dt.date(2026, 1, 1), None], "datetime64[us]", "9999-12-31"),
        ([dt.datetime(2026, 1, 1, tzinfo=UTC), dt.datetime(2026, 7, 1, 5, tzinfo=UTC), None],
         "datetime64[ns, UTC]", "2026-01-01 00:00:00+00:00"),
        ([dt.datetime(2026, 1, 1, tzinfo=dt.timezone(dt.timedelta(hours=2))), None],
         "object", "2026-01-01 00:00:00+02:00"),
        ([2**70, 1], "float64", str(float(2**70))),
        ([D("1E+3"), D("2")], "float64", "1000.0"),
        ([None, None], "object", "None"),
        ([1, "a"], "object", "1"),
        ([float("inf"), 1.5, float("nan")], "float64", "inf"),
        (["a\r\nb,\"c\"", "None", "null"], "object", "a\r\nb,\"c\""),
        ([b"x", b"y"], "object", "b'x'"),
    ],
)
async def test_values_a_database_can_give(monkeypatch, values, dtype, shown):
    column = _load(await _query(monkeypatch, ["v"], [(v,) for v in values]))["v"]
    assert str(column.dtype) == dtype
    assert len(column) == len(values)
    first = column.iloc[0]
    assert (str(first.date()) if dtype == "datetime64[us]" else str(first)) == shown
    assert column.isna().sum() == sum(v is None or v != v for v in values)


async def test_a_query_with_no_rows_keeps_its_columns(monkeypatch):
    df = _load(await _query(monkeypatch, ["a", "b"], []))
    assert list(df.columns) == ["a", "b"] and len(df) == 0


@pytest.mark.parametrize("limit, message", [({"maxRows": 5}, "more than 5 rows"), ({"maxBytes": 20}, "limit of 20 bytes")])
async def test_the_limits_still_apply_and_leave_nothing_behind(monkeypatch, tmp_path, limit, message):
    with pytest.raises(AppException) as error:
        await _query(monkeypatch, ["a"], [(i,) for i in range(4)], [(i,) for i in range(40)], **limit)
    assert message in error.value.error_detail
    assert not list((tmp_path / "train" / "t").iterdir())


async def test_the_time_limit_covers_writing_the_parquet_file(monkeypatch, tmp_path):
    typed = training_parquet._typed

    def slow(*args):
        time.sleep(0.4)
        return typed(*args)

    monkeypatch.setattr(training_parquet, "_typed", slow)
    with pytest.raises(AppException) as error:
        await _query(monkeypatch, ["a"], [(1,)], timeoutSeconds=0.2)
    assert "timed out after 0.2 seconds" in error.value.error_detail
    for _ in range(40):
        if not list((tmp_path / "train" / "t").iterdir()):
            break
        await asyncio.sleep(0.05)
    assert not list((tmp_path / "train" / "t").iterdir())


async def test_a_large_extract_is_converted_in_chunks(monkeypatch, tmp_path):
    monkeypatch.setattr(training_parquet, "CHUNK_ROWS", 3)
    sizes = []
    typed = training_parquet._typed
    monkeypatch.setattr(training_parquet, "_typed", lambda c, d: (sizes.append(len(c)), typed(c, d))[1])
    rows = [(None if i < 4 else i, "x" if i % 2 else None) for i in range(10)]
    df = _load(await _query(monkeypatch, ["n", "s"], rows))
    assert sizes == [3, 3, 3, 1]
    assert str(df["n"].dtype) == "Int64" and df["n"].tolist()[4:] == [4, 5, 6, 7, 8, 9]


CSV = (
    "id,zip,qty,rate,ok,maybe,mixed,when,none\n"
    "1,00123,5,1,True,True,1,2026-01-01,\n"
    "2,02134,,2.5,False,,a,2026-01-02,\n"
    "3,00007,7,3,True,False,NA,2026-01-03,\n"
)


@pytest.mark.parametrize("chunk_rows", [1, 2, 50_000])
async def test_an_uploaded_csv_gets_the_types_it_always_had(monkeypatch, tmp_path, chunk_rows):
    monkeypatch.setattr(training_parquet, "CHUNK_ROWS", chunk_rows)
    parquet = _load(await _upload(tmp_path, "u.csv", lambda p: p.write_text(CSV)))
    monkeypatch.setattr(training_parquet, "writes_parquet", AsyncMock(return_value=False))
    csv = _load(await _upload(tmp_path, "u.csv", lambda p: p.write_text(CSV)))

    trained = [ml_utils.normalize_dtypes_for_training(frame) for frame in (parquet, csv)]
    assert trained[0].dtypes.to_dict() == trained[1].dtypes.to_dict()
    pd.testing.assert_frame_equal(trained[0], trained[1])
    assert trained[0]["maybe"].tolist()[0] is True


async def test_the_dates_of_a_csv_keep_their_written_order(monkeypatch, tmp_path):
    text = "day;price;code\n03/04/2026;1,5;007\n15/04/2026;2,5;010\n"
    reading = {"csvEncoding": "auto", "csvDateOrder": "auto", "csvDecimalSign": "auto"}
    output = await _upload(tmp_path, "d.csv", lambda p: p.write_text(text), **reading)

    async def run(_code, df, _url, raise_on_error=False):
        return df.rename(columns={"day": "visit"}), None, {}

    monkeypatch.setattr(ml_utils, "execute_and_process_preprocessing_code", run)
    after = await _node(TrainPreprocessNode, "preprocessingNode").process(
        {"pythonCode": "x", "fileUrl": output["data_path"]}
    )
    for result, column in ((output, "day"), (after, "visit")):
        df = _load(result)
        assert ml_utils.date_orders(df) == {column: "day_first"}
        assert df[column].dt.month.tolist() == [4, 4]
        assert df["price"].tolist() == [1.5, 2.5] and df["code"].tolist() == ["007", "010"]


def _typed_frame():
    return pd.DataFrame({
        "n": pd.array([1, None], dtype="Int64"),
        "x": [0.5, 1.5],
        "s": ["01", None],
        "b": pd.array([True, None], dtype="boolean"),
        "d": pd.to_datetime(["2026-01-01", None]),
        "c": pd.Series(["lo", "hi"], dtype="category"),
    })


async def test_parquet_upload_through_preprocessing_keeps_its_types(tmp_path):
    output = await _upload(tmp_path, "u.parquet", lambda p: _typed_frame().to_parquet(p))
    before = _load(output)
    after = await _node(TrainPreprocessNode, "preprocessingNode").process({
        "pythonCode": "def executable_function(params):\n    return params['df']",
        "fileUrl": output["data_path"],
    })
    assert after["success"] and after["data_path"].endswith("_preprocess.parquet")
    expected = {"n": "Int64", "x": "float64", "s": "object", "b": "boolean", "d": "datetime64[ns]", "c": "category"}
    for df in (before, _load(after)):
        assert {c: str(t) for c, t in df.dtypes.items()} == expected
        assert df["s"].iloc[0] == "01" and df["c"].tolist() == ["lo", "hi"]


async def test_an_exact_number_in_an_uploaded_parquet_file_is_a_number(tmp_path):
    frame = pd.DataFrame({"p": [D("1.25"), D("2.00")]})
    df = _load(await _upload(tmp_path, "u.parquet", lambda p: frame.to_parquet(p)))
    assert df["p"].tolist() == [1.25, 2.0]


def test_what_a_script_can_return(tmp_path):
    frame = pd.DataFrame({
        "mixed": [1, "a", None],
        "list": [[1], [2], None],
        "blank": ["", "x", "NA"],
        "range": pd.cut([1, 5, 9], 2),
        "half": np.array([1, 2, 3], dtype="float16"),
        "gap": pd.to_timedelta([1, 2, 3], unit="h"),
        7: [1, 2, 3],
    }, index=[5, 5, 9])
    path = tmp_path / "f.parquet"
    training_parquet.write_frame(frame, path, {})
    df = training_parquet.read_frame(path)
    assert list(df.columns) == ["mixed", "list", "blank", "range", "half", "gap", "7"]
    assert df["mixed"].tolist() == ["1", "a", None] and df["list"].tolist() == ["[1]", "[2]", None]
    assert df["blank"].tolist() == [None, "x", "NA"]
    assert isinstance(df["range"].iloc[0], str)
    assert df["7"].tolist() == [1, 2, 3]
    assert df["half"].dtype == "float64" and df["half"].tolist() == [1.0, 2.0, 3.0]
    assert list(df.index) == [0, 1, 2]


def test_true_false_among_missing_values_reads_back_as_from_a_csv(tmp_path):
    path = tmp_path / "f.parquet"
    training_parquet.write_frame(pd.DataFrame({"ok": [True, None, False], "words": ["true", None, "x"]}), path, {})
    df = training_parquet.read_frame(path)
    assert df["ok"].dtype == object and df["ok"].iloc[0] is True and df["ok"].isna().tolist() == [False, True, False]
    assert df["words"].tolist() == ["true", None, "x"]


@pytest.mark.parametrize("spelling", ["true", "TRUE", "True"])
def test_every_spelling_of_true_in_an_uploaded_csv(tmp_path, spelling):
    source = tmp_path / "u.csv"
    source.write_text(f"ok,n\n{spelling},1\n,2\nfalse,3\n")
    expected = pd.read_csv(source)
    df = training_parquet.read_frame(training_parquet.csv_to_parquet(source, ["ok", "n"], {}, has_types=False))
    pd.testing.assert_frame_equal(df, expected)


def test_text_a_script_made_of_missing_values_is_missing(tmp_path):
    source, path = tmp_path / "in.parquet", tmp_path / "out.parquet"
    frame = pd.DataFrame({"city": ["x", None], "n": [1.0, None], "name": ["None", "nan"]})
    training_parquet.write_frame(frame, source, {}, None)
    # The names were real text in a file with types: write them as the database gave them.
    pq.write_table(pa.table({"city": ["x", None], "n": [1.0, None], "name": ["None", "y"]}), source)
    result = training_parquet.read_frame(source).astype({"city": "str", "n": "str"})
    training_parquet.write_frame(result, path, {}, source)
    df = training_parquet.read_frame(path)
    assert df["city"].tolist() == ["x", None] and df["n"].tolist() == ["1.0", None]
    assert df["name"].tolist() == ["None", "y"]
    # The same script on a CSV, where the words always mean a missing value.
    training_parquet.write_frame(result, path, {}, tmp_path / "in.csv")
    assert training_parquet.read_frame(path)["name"].tolist() == [None, "y"]


def test_an_index_saved_with_a_name_stays_a_column(tmp_path):
    named, plain = tmp_path / "a.parquet", tmp_path / "b.parquet"
    frame = pd.DataFrame({"customer": ["a", "a", "b"], "v": [1, 2, 3]})
    frame.groupby("customer").sum().to_parquet(named)
    frame.iloc[[2, 0]].to_parquet(plain)
    assert sorted(training_parquet.read_frame(named).columns) == ["customer", "v"]
    assert list(training_parquet.read_frame(plain).columns) == ["customer", "v"]


@pytest.mark.parametrize("values", [np.zeros(1_000_000, dtype="int64"), ["x" * 1000] * 10_000])
def test_a_small_file_that_is_huge_once_read_is_refused(tmp_path, monkeypatch, values):
    path = tmp_path / "f.parquet"
    pq.write_table(pa.table({"a": pa.array(values)}), path)
    assert path.stat().st_size < 100_000
    monkeypatch.setattr(settings, "ML_EXTRACT_MAX_BYTES", 1_000_000)
    with pytest.raises(AppException) as error:
        ml_utils.load_resolved_csv(path)
    assert "too large" in error.value.error_detail
    assert len(training_parquet.read_frame(path, nrows=5)) == 5
    monkeypatch.setattr(settings, "ML_EXTRACT_MAX_BYTES", 10_000_000)
    assert len(ml_utils.load_resolved_csv(path)) == len(values)


LONG_IDS = [2**64 - 1, 2**64 - 2, 5]


@pytest.mark.parametrize("values", [LONG_IDS, [D(v) for v in LONG_IDS]])
async def test_long_ids_keep_their_last_digits(monkeypatch, tmp_path, values):
    column = _load(await _query(monkeypatch, ["v"], [(v,) for v in values]))["v"]
    assert str(column.dtype) == "UInt64" and column.tolist() == LONG_IDS
    source = tmp_path / "u.csv"
    source.write_text("v\n" + "\n".join(map(str, LONG_IDS)) + "\n")
    monkeypatch.setattr(training_parquet, "CHUNK_ROWS", 1)
    uploaded = training_parquet.read_frame(training_parquet.csv_to_parquet(source, ["v"], {}, has_types=False))["v"]
    assert uploaded.dtype == "uint64" and uploaded.tolist() == LONG_IDS
    assert ml_utils.normalize_dtypes_for_training(uploaded.to_frame())["v"].min() == 5


def test_real_words_in_a_column_the_script_renamed(tmp_path):
    source, path = tmp_path / "in.parquet", tmp_path / "out.parquet"
    pq.write_table(pa.table({"x": ["a", "None"], "n": [1, 2]}), source)
    training_parquet.write_frame(training_parquet.read_frame(source).rename(columns={"x": "y"}), path, {}, source)
    assert training_parquet.read_frame(path)["y"].tolist() == ["a", "None"]


def test_a_csv_copy_writes_each_date_column_one_way(tmp_path, monkeypatch):
    monkeypatch.setattr(training_parquet, "CHUNK_ROWS", 2)
    path, copy = tmp_path / "f.parquet", tmp_path / "f.csv"
    times = pd.to_datetime(["2026-01-01", "2026-01-02", "2026-01-03", None, "2026-01-04 09:30"], format="ISO8601")
    training_parquet.write_frame(pd.DataFrame({"day": times.normalize(), "at": times}), path, {})
    training_parquet.write_csv(path, copy)
    text = pd.read_csv(copy, dtype=str)
    assert text["at"].dropna().str.len().unique().tolist() == [19]
    assert text["day"].dropna().str.len().unique().tolist() == [10]
    assert pd.to_datetime(text["at"]).tolist()[4] == times[4]


def test_working_out_types_stops_when_the_extraction_timed_out(tmp_path):
    source, stop = tmp_path / "u.csv", threading.Event()
    source.write_text("a\n1\n")
    stop.set()
    with pytest.raises(training_parquet.Cancelled):
        training_parquet.infer_csv_dtypes(source, {}, stop)


async def test_a_conversion_still_waiting_for_a_thread_leaves_no_file(monkeypatch, tmp_path):
    csv = tmp_path / "x.csv"
    csv.write_text("a\n1\n")

    async def never_starts(function):
        raise asyncio.CancelledError

    monkeypatch.setattr(asyncio, "to_thread", never_starts)
    with pytest.raises(asyncio.CancelledError):
        await TrainDataSourceNode._as_parquet((str(csv), ["a"], 1, []), {}, has_types=False)
    assert not csv.exists()


@pytest.mark.parametrize("frame", [pd.DataFrame(), pd.DataFrame({"a": pd.Series(dtype="int64")})])
def test_an_empty_frame(tmp_path, frame):
    path = tmp_path / "f.parquet"
    training_parquet.write_frame(frame, path, {})
    df = training_parquet.read_frame(path)
    assert list(df.columns) == list(frame.columns) and len(df) == 0


def test_a_failed_write_leaves_no_half_file(tmp_path):
    stop = threading.Event()
    stop.set()
    with pytest.raises(training_parquet.Cancelled):
        training_parquet._write(iter([pd.DataFrame({"a": [1]})]), tmp_path / "f.parquet", {}, stop)
    assert not list(tmp_path.iterdir())


def test_first_rows_and_csv_copy(tmp_path, monkeypatch):
    monkeypatch.setattr(training_parquet, "CHUNK_ROWS", 2)
    path = tmp_path / "f.parquet"
    frame = pd.DataFrame({"code": ["01", None, "a,b"], "day": pd.to_datetime(["2026-01-01"] * 3), "n": [1, 2, 3]})
    training_parquet.write_frame(frame, path, {"day": "day_first"})
    first = ml_utils.read_node_output(path, nrows=1)
    assert first["code"].tolist() == ["01"] and ml_utils.date_orders(first) == {"day": "day_first"}
    copy = tmp_path / "f.csv"
    training_parquet.write_csv(path, copy)
    assert copy.read_text() == 'code,day,n\n01,2026-01-01,1\n,2026-01-01,2\n"a,b",2026-01-01,3\n'


@pytest.mark.parametrize("node", [True, False])
async def test_a_script_that_opens_the_file_as_csv_is_told_what_to_change(monkeypatch, node):
    output = await _query(monkeypatch, ["a"], [(1,)])
    code = "import pandas as pd\ndef executable_function(params):\n    return pd.read_csv(params['fileUrl'])"
    if node:
        result = await _node(TrainPreprocessNode, "preprocessingNode").process(
            {"pythonCode": code, "fileUrl": output["data_path"]}
        )
        assert "pd.read_parquet instead of pd.read_csv" in str(result)
    assert training_parquet.script_hint(code, "t/x.csv") == ""
    assert training_parquet.script_hint("return params['df']", "t/x.parquet") == ""


async def test_the_module_reads_the_switch(monkeypatch):
    from app.modules.workflow.engine.nodes.ml import train_model_node

    monkeypatch.undo()
    monkeypatch.setattr(train_model_node, "_ml_redesign_on", AsyncMock(return_value=True))
    assert await training_parquet.writes_parquet() is True
    assert train_data_source_node.training_parquet is training_parquet
    assert settings.ML_EXTRACT_CHUNK_ROWS > 0


async def test_a_true_false_target_with_gaps_is_still_a_class(monkeypatch, tmp_path):
    from app.modules.workflow.engine.nodes.ml.train_model_node import TrainModelNode

    path = tmp_path / "train" / "f.parquet"
    path.parent.mkdir()
    churned = pd.array([True, False, None] * 20, dtype="boolean")
    training_parquet.write_frame(pd.DataFrame({"n": range(60), "churned": churned}), path, {})
    seen = {}

    class Stop(Exception):
        pass

    original = TrainModelNode._is_classification_task

    def recorded(self, *args):
        seen["class"] = original(self, *args)
        raise Stop

    monkeypatch.setattr(TrainModelNode, "_is_classification_task", recorded)
    node = _node(TrainModelNode, "trainModelNode")
    with pytest.raises(Exception):
        await node.process({
            "name": "m", "modelType": "xgboost", "fileUrl": str(path), "targetColumn": "churned",
            "featureColumns": ["n"], "validationSplit": 0.2, "taskType": "auto",
        })
    assert seen["class"] is True
