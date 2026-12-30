"""A CSV's dates and decimal commas from Train Data Source to a prediction."""

import pytest

from app.core.exceptions.exception_classes import AppException
from app.modules.workflow.engine.nodes.ml import ml_utils, training_data_storage
from app.modules.workflow.engine.nodes.ml.ml_model_inference_node import _replay_feature_engineering
from app.modules.workflow.engine.nodes.ml.train_data_source_node import TrainDataSourceNode
from app.modules.workflow.engine.nodes.ml.train_model_node import TrainModelNode
from app.modules.workflow.engine.nodes.ml.train_preprocess_node import TrainPreprocessNode
from app.modules.workflow.engine.workflow_state import WorkflowState

CSV = "day;price\n03/04/2026;1,5\n15/04/2026;2,5\n16/04/2026;3,5\n"
NEW = {"csvEncoding": "auto", "csvDateOrder": "auto", "csvDecimalSign": "auto"}


@pytest.fixture(autouse=True)
def _volume(tmp_path, monkeypatch):
    monkeypatch.setattr(ml_utils, "DATA_VOLUME", tmp_path)

    async def no_directories():
        return []

    async def keep_local(*_args, **_kwargs):
        return None

    async def load(file_url, thread_id=None):
        return ml_utils.load_csv_file(file_url, thread_id)

    monkeypatch.setattr(ml_utils, "extra_csv_directories", no_directories)
    monkeypatch.setattr(training_data_storage, "save_training_data", keep_local)
    monkeypatch.setattr(training_data_storage, "fetch_training_data", keep_local)
    monkeypatch.setattr(training_data_storage, "load_training_csv", load)


def _node(node_class, node_type, data=None):
    config = {"id": "n", "type": node_type, "data": data or {}}
    state = WorkflowState(
        workflow={"nodes": [config], "source_edges": {}, "target_edges": {}}, initial_values={}, thread_id="t"
    )
    state.start_node_execution("n")
    return node_class("n", config, state)


async def _source(tmp_path, settings, content=CSV):
    upload = tmp_path / "upload.csv"
    upload.write_text(content, encoding="utf-8")
    config = {"sourceType": "csv", "csvFilePath": str(upload), "csvFileName": "upload.csv", **settings}
    return await _node(TrainDataSourceNode, "trainDataSourceNode").process(config)


def _date_parts(node, df, column="day"):
    day, _, steps = node._engineer_features(
        ml_utils.normalize_dtypes_for_training(df)[[column]],
        None,
        [{"newColumnName": "d", "strategy": "datetime_features", "datetimeColumn": column,
          "datetimeParts": ["month", "day"]}],
    )
    return day, steps


@pytest.mark.parametrize("preprocessing", [None, "adds a column", "renames the date", "writes it as text"])
@pytest.mark.asyncio
async def test_a_prediction_reads_a_date_the_way_training_did(tmp_path, monkeypatch, preprocessing):
    output = await _source(tmp_path, NEW)
    assert output["metadata"]["csvReading"]["dates"][0]["order"] == "day_first"
    path = output["data_path"]

    column = "visit" if preprocessing == "renames the date" else "day"
    if preprocessing:
        async def run(_code, df, _url, raise_on_error=False):
            if preprocessing == "writes it as text":
                df = df.assign(day=df["day"].dt.strftime("%Y-%m-%d"))
            return df.assign(double=df["price"] * 2).rename(columns={"day": column}), None, {}

        monkeypatch.setattr(ml_utils, "execute_and_process_preprocessing_code", run)
        result = await _node(TrainPreprocessNode, "preprocessingNode").process({"pythonCode": "x", "fileUrl": path})
        path = result["data_path"]

    df = ml_utils.load_csv_file(path, "t")
    assert df["price"].tolist() == [1.5, 2.5, 3.5]
    node = _node(TrainModelNode, "trainModelNode")
    node._date_orders = ml_utils.date_orders(df)
    trained, steps = _date_parts(node, df, column)
    assert trained["d_month"].tolist() == [4, 4, 4]

    # The same text a caller would send: 3 April, not 4 March.
    for sent in ("03/04/2026", "2026-04-03"):
        replayed = _replay_feature_engineering({column: [sent]}, steps, 1)
        assert [replayed["d_month"][0], replayed["d_day"][0]] == [4, 3]


@pytest.mark.asyncio
async def test_date_features_still_refuse_an_order_nothing_shows(tmp_path):
    content = "day;price\n03/04/2026;1,5\n05/06/2026;2,5\n"
    node = _node(TrainModelNode, "trainModelNode")
    df = ml_utils.load_csv_file((await _source(tmp_path, NEW, content))["data_path"], "t")
    node._date_orders = ml_utils.date_orders(df)
    with pytest.raises(AppException) as error:
        _date_parts(node, df)
    assert "choose the Date Format in the Train Data Source node" in error.value.error_detail

    chosen = await _source(tmp_path, {**NEW, "csvDateOrder": "month_first"}, content)
    df = ml_utils.load_csv_file(chosen["data_path"], "t")
    node._date_orders = ml_utils.date_orders(df)
    assert _date_parts(node, df)[0]["d_month"].tolist() == [3, 5]


@pytest.mark.asyncio
async def test_a_saved_node_gives_the_same_output_as_before(tmp_path):
    output = await _source(tmp_path, {})
    assert "csvReading" not in output["metadata"]
    df = ml_utils.load_csv_file(output["data_path"], "t")
    assert df["day"].tolist() == ["03/04/2026", "15/04/2026", "16/04/2026"]
    assert df["price"].tolist() == ["1,5", "2,5", "3,5"]
    assert not list(tmp_path.rglob("*.dtypes.json"))


@pytest.mark.asyncio
async def test_a_wrong_setting_fails_the_node_with_the_reason(tmp_path):
    with pytest.raises(AppException) as error:
        await _source(tmp_path, {"csvDateOrder": "year_first"})
    assert "Date format 'year_first' isn't supported" in error.value.error_detail
