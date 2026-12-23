"""
GEN-95 (scope item 1.14): a scheduled run that ends as kept, stopped or
failed sends a Slack or email alert naming the model and the outcome.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from app.services import ml_run_alerts as alerts


class TestOutcome:
    @pytest.mark.parametrize(
        "status, output, outcome",
        [
            ("failed", None, alerts.FAILED),
            ("cancelled", None, alerts.STOPPED),
            ("completed", {"output": {"quality_gate": {"decision": "kept_live", "reason": "worse"}}}, alerts.KEPT),
            ("completed", {"output": {"quality_gate": {"decision": "promoted"}}}, None),
            ("completed", {"output": {"metrics": {}}}, None),
            ("running", None, None),
        ],
    )
    def test_only_runs_that_did_not_go_live_are_alerted(self, status, output, outcome):
        assert alerts.run_outcome(status, output) == outcome

    def test_a_completed_run_kept_as_a_candidate_is_kept(self):
        assert alerts.run_outcome("completed", {"output": {}}, kept_candidate=True) == alerts.KEPT
        # A failure stays a failure, whatever it registered.
        assert alerts.run_outcome("failed", None, kept_candidate=True) == alerts.FAILED

    def test_scores_are_shown_in_a_fixed_order_and_skip_non_numbers(self):
        metrics = {"mae": 2.0, "accuracy": 0.9, "f1_score": True, "notes": "x", "rmse": float(3)}
        assert alerts.format_scores(metrics) == "accuracy 0.9, rmse 3, mae 2"
        assert alerts.format_scores({}) == alerts.format_scores(None) == "not scored"

    def test_an_enum_status_reads_the_same(self):
        from app.db.models.ml_model_pipeline import PipelineRunStatus

        assert alerts.run_outcome(PipelineRunStatus.FAILED, None) == alerts.FAILED

    def test_secrets_and_links_in_an_error_never_leave_the_app(self):
        error = (
            "OperationalError: could not connect to postgresql://svc:S3cret@db.internal/core\n"
            "Traceback (most recent call last): ..."
        )
        reason = alerts.run_reason(alerts.FAILED, error, None)
        assert reason == "OperationalError: could not connect to [link]"
        assert "S3cret" not in reason and "Traceback" not in reason
        for secret in ["xoxb-123-abc", "sk-abcdefghijkl", "api_key=abc123", "Bearer eyJhbGciOi", "A" * 40]:
            assert secret not in alerts.safe_reason(f"failed with {secret} here")
        assert len(alerts.safe_reason("x " * 400)) == alerts.MAX_REASON

    @pytest.mark.parametrize("error, shown", [
        (
            "Error executing node train: File not found: /app/uploads/tenant_a1/ml/acc_pr_1422_training_data_mxn6nwagxe4.csv",
            "Error executing node train: File not found: acc_pr_1422_training_data_mxn6nwagxe4.csv",
        ),
        ("File not found: C:\\data\\churn.csv", "File not found: churn.csv"),
        ("File not found: 0f9a8b7c6d5e4f3a2b1c0d9e8f7a6b5c4d3e2f1a.parquet",
         "File not found: 0f9a8b7c6d5e4f3a2b1c0d9e8f7a6b5c4d3e2f1a.parquet"),
        ("File not found: ./churn.csv", "File not found: churn.csv"),
    ])
    def test_a_missing_file_is_named_by_its_base_name(self, error, shown):
        assert alerts.safe_reason(error) == shown

    def test_a_long_secret_at_the_end_of_a_sentence_is_still_hidden(self):
        token = "Zq8" * 14
        assert token not in alerts.safe_reason(f"Auth failed for {token}.")

    def test_the_reason_is_the_error_or_the_gate_decision(self):
        kept = {"output": {"quality_gate": {"decision": "kept_live", "reason": "RMSE 9.1 is worse than live 8.0"}}}
        assert alerts.run_reason(alerts.KEPT, None, kept) == "RMSE 9.1 is worse than live 8.0"
        assert alerts.run_reason(alerts.FAILED, "  Train Model failed: no rows  ", None) == "Train Model failed: no rows"
        assert alerts.run_reason(alerts.STOPPED, None, None) is None


def test_the_alert_names_the_model_and_the_outcome():
    alert = alerts.RunAlert(
        model_name="Churn <model>", outcome=alerts.FAILED, run_id="r-1", reason="no rows", url="http://app/ml-models/1"
    )
    assert alert.subject == "Scheduled run of Churn <model> failed"
    assert "Model: Churn <model>" in alert.text and "Outcome: failed" in alert.text
    assert "Why: no rows" in alert.text and "http://app/ml-models/1" in alert.text
    assert "Churn &lt;model&gt;" in alert.html and "<model>" not in alert.html


def test_slack_mentions_and_links_in_a_model_name_are_shown_as_text():
    alert = alerts.RunAlert(
        model_name="Churn <!channel> <https://phish.example|Log in>", outcome=alerts.FAILED,
        run_id="r", reason=None, url=None,
    )
    assert "<!channel>" not in alert.slack_text and "<https://" not in alert.slack_text
    assert "&lt;!channel&gt;" in alert.slack_text


def test_the_email_subject_is_one_line():
    alert = alerts.RunAlert(model_name="Churn\r\nBcc: x@evil.io", outcome=alerts.FAILED, run_id="r", reason=None, url=None)
    assert "\n" not in alert.subject and "\r" not in alert.subject


def test_the_newest_active_setting_is_used():
    old = SimpleNamespace(values={"slack_channel": "#old"}, is_active=1, updated_at="2026-01-01")
    new = SimpleNamespace(values={"slack_channel": "#new"}, is_active=1, updated_at="2026-06-01")
    assert alerts._active_values([new, old]) == {"slack_channel": "#new"}
    assert alerts._active_values([old, new]) == {"slack_channel": "#new"}


def test_the_model_link_needs_a_web_address():
    assert alerts.model_page_url("https://ga.example.com/", "m1") == "https://ga.example.com/ml-models/m1"
    assert alerts.model_page_url(None, "m1") is None
    assert alerts.model_page_url("javascript:alert(1)", "m1") is None
    no_link = alerts.RunAlert(model_name="Churn", outcome=alerts.FAILED, run_id="r", reason=None, url=None)
    assert "Open the model" not in no_link.text


def test_email_recipients_are_split_and_cleaned():
    assert alerts.parse_emails("a@x.io; b@x.io,\n a@x.io, not-an-email ,") == ["a@x.io", "b@x.io"]
    assert alerts.parse_emails(["c@x.io", "d@x.io"]) == ["c@x.io", "d@x.io"]
    assert alerts.parse_emails(None) == []


def _row(values, active=1):
    return SimpleNamespace(values=values, is_active=active)


def _repo(by_type):
    return SimpleNamespace(get_by_type=AsyncMock(side_effect=lambda t: by_type.get(t, [])))


class TestRecipients:
    @pytest.mark.asyncio
    async def test_emails_and_slack_come_from_the_active_settings(self):
        repo = _repo({
            alerts.ALERT_SETTINGS_TYPE: [_row({"email_recipients": "old@x.io"}, active=0),
                                         _row({"email_recipients": "o@x.io", "slack_channel": "#ml",
                                               "app_link": "https://ga.example.com"})],
            alerts.SLACK_SETTINGS_TYPE: [_row({"slack_bot_token": "xoxb-1"})],
        })
        got = await alerts.load_recipients(repo)
        assert got == alerts.AlertRecipients(
            emails=["o@x.io"], slack_channel="#ml", slack_token="xoxb-1", app_link="https://ga.example.com"
        )
        assert got.any

    @pytest.mark.asyncio
    async def test_nothing_set_means_no_one_to_tell(self):
        got = await alerts.load_recipients(_repo({}))
        assert got.emails == [] and got.slack_channel is None and not got.any

    @pytest.mark.asyncio
    async def test_a_broken_slack_setting_still_leaves_the_emails(self):
        repo = SimpleNamespace(get_by_type=AsyncMock(side_effect=lambda t: (
            [_row({"email_recipients": "o@x.io", "slack_channel": "#ml"})] if t == alerts.ALERT_SETTINGS_TYPE
            else (_ for _ in ()).throw(RuntimeError("db hiccup"))
        )))
        got = await alerts.load_recipients(repo)
        assert got.emails == ["o@x.io"] and got.slack_token is None and got.any

    @pytest.mark.asyncio
    async def test_a_channel_without_a_slack_token_is_not_a_recipient(self):
        got = await alerts.load_recipients(_repo({alerts.ALERT_SETTINGS_TYPE: [_row({"slack_channel": "#ml"})]}))
        assert got.slack_token is None and not got.any


ALERT = alerts.RunAlert(model_name="Churn", outcome=alerts.KEPT, run_id="r", reason=None, url="u")


class TestSend:
    @pytest.mark.asyncio
    async def test_it_sends_by_email_and_slack(self):
        email = SimpleNamespace(send=AsyncMock(return_value={"sent": True}))
        connector = SimpleNamespace(sanitize_channel=AsyncMock(), send_slack_message=AsyncMock())
        factory = MagicMock(return_value=connector)
        recipients = alerts.AlertRecipients(emails=["o@x.io"], slack_channel="#ml", slack_token="t")

        assert await alerts.send_alert(ALERT, recipients, email, factory) == {"email": True, "slack": True}
        assert email.send.await_args.kwargs["to"] == ["o@x.io"]
        assert email.send.await_args.kwargs["subject"].startswith("Scheduled run of Churn was kept")
        factory.assert_called_once_with("t", "#ml")
        assert "Model: Churn" in connector.send_slack_message.await_args.args[0]
        assert connector.send_slack_message.await_args.args[0] == ALERT.slack_text

    @pytest.mark.asyncio
    async def test_one_channel_failing_does_not_stop_the_other(self):
        email = SimpleNamespace(send=AsyncMock(side_effect=RuntimeError("smtp down")))
        connector = SimpleNamespace(sanitize_channel=AsyncMock(), send_slack_message=AsyncMock())
        recipients = alerts.AlertRecipients(emails=["o@x.io"], slack_channel="#ml", slack_token="t")

        assert await alerts.send_alert(ALERT, recipients, email, MagicMock(return_value=connector)) == {
            "email": False, "slack": True,
        }


class TestAlertScheduledRun:
    def _session(self, run, model, run_versions=(), live=None):
        """run_versions: the candidate-stage versions the run registered; live: the Active one."""
        async def get(model_cls, _id, **kw):
            # Rows the pipeline task loaded before the run must be read again.
            assert kw.get("populate_existing") is True, model_cls.__name__
            return {"MLModelPipelineRun": run, "MLModelVersion": live}.get(model_cls.__name__, model)

        async def execute(_query):
            return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: list(run_versions)))

        return SimpleNamespace(get=get, execute=execute)

    def _kept_setup(self, metrics):
        run = self._run("completed")
        live = SimpleNamespace(id=uuid4(), version_number=1, training_metrics={"rmse": 8.0, "r2_score": 0.81})
        candidate = SimpleNamespace(id=uuid4(), version_number=2, training_metrics=metrics)
        model = SimpleNamespace(name="Churn", active_version_id=live.id)
        return run, self._session(run, model, [candidate], live)

    def _run(self, status="failed", output=None):
        return SimpleNamespace(id=uuid4(), model_id=uuid4(), status=status, execution_output=output, error_message="boom")

    @pytest.mark.asyncio
    async def test_switch_off_sends_nothing(self):
        flags = SimpleNamespace(is_enabled=AsyncMock(return_value=False))
        with patch("app.services.feature_flag.FeatureFlagService", return_value=flags), \
                patch.object(alerts, "send_alert", AsyncMock()) as send:
            assert await alerts.alert_scheduled_run(self._session(self._run(), None), uuid4()) is None
        send.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_switch_on_a_failed_run_alerts_with_the_model_name(self):
        flags = SimpleNamespace(is_enabled=AsyncMock(return_value=True))
        recipients = alerts.AlertRecipients(
            emails=["o@x.io"], slack_channel=None, slack_token=None, app_link="https://ga.example.com/"
        )
        run = self._run()
        with patch("app.services.feature_flag.FeatureFlagService", return_value=flags), \
                patch.object(alerts, "load_recipients", AsyncMock(return_value=recipients)), \
                patch.object(alerts, "send_alert", AsyncMock(return_value={"email": True})) as send:
            await alerts.alert_scheduled_run(self._session(run, SimpleNamespace(name="Churn")), run.id)
        alert = send.await_args.args[0]
        assert (alert.model_name, alert.outcome, alert.reason) == ("Churn", alerts.FAILED, "boom")
        assert alert.url == f"https://ga.example.com/ml-models/{run.model_id}"

    @pytest.mark.asyncio
    async def test_a_run_that_went_live_sends_nothing(self):
        flags = SimpleNamespace(is_enabled=AsyncMock(return_value=True))
        with patch("app.services.feature_flag.FeatureFlagService", return_value=flags), \
                patch.object(alerts, "send_alert", AsyncMock()) as send:
            await alerts.alert_scheduled_run(self._session(self._run("completed"), None), uuid4())
        send.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_completed_run_kept_as_a_candidate_alerts_with_both_scores(self):
        # GEN-174: no quality-gate decision is written, yet the run's version
        # was kept beside the Active one, so the team hears about it.
        flags = SimpleNamespace(is_enabled=AsyncMock(return_value=True))
        recipients = alerts.AlertRecipients(emails=["o@x.io"], slack_channel=None, slack_token=None)
        run, session = self._kept_setup({"rmse": 9.12345, "r2_score": 0.7, "mae": 6.5})
        with patch("app.services.feature_flag.FeatureFlagService", return_value=flags), \
                patch.object(alerts, "load_recipients", AsyncMock(return_value=recipients)), \
                patch.object(alerts, "send_alert", AsyncMock(return_value={"email": True})) as send:
            await alerts.alert_scheduled_run(session, run.id)
        alert = send.await_args.args[0]
        assert (alert.model_name, alert.outcome) == ("Churn", alerts.KEPT)
        assert alert.subject == "Scheduled run of Churn was kept as a candidate; the live version stays live"
        assert "Candidate v2 scores: r2_score 0.7, rmse 9.123, mae 6.5" in alert.text
        assert "Live version v1 scores: r2_score 0.81, rmse 8" in alert.text

    @pytest.mark.asyncio
    async def test_a_kept_candidate_without_scores_says_so(self):
        flags = SimpleNamespace(is_enabled=AsyncMock(return_value=True))
        recipients = alerts.AlertRecipients(emails=["o@x.io"], slack_channel=None, slack_token=None)
        run, session = self._kept_setup(None)
        with patch("app.services.feature_flag.FeatureFlagService", return_value=flags), \
                patch.object(alerts, "load_recipients", AsyncMock(return_value=recipients)), \
                patch.object(alerts, "send_alert", AsyncMock(return_value={"email": True})) as send:
            await alerts.alert_scheduled_run(session, run.id)
        assert "Candidate v2 scores: not scored" in send.await_args.args[0].text

    @pytest.mark.asyncio
    async def test_a_run_kept_on_a_model_with_nothing_live_alerts_without_naming_a_live_version(self):
        flags = SimpleNamespace(is_enabled=AsyncMock(return_value=True))
        recipients = alerts.AlertRecipients(emails=["o@x.io"], slack_channel=None, slack_token=None)
        run = self._run("completed")
        candidate = SimpleNamespace(id=uuid4(), version_number=2, training_metrics={"rmse": 7.0})
        model = SimpleNamespace(name="Churn", active_version_id=None)
        with patch("app.services.feature_flag.FeatureFlagService", return_value=flags), \
                patch.object(alerts, "load_recipients", AsyncMock(return_value=recipients)), \
                patch.object(alerts, "send_alert", AsyncMock(return_value={"email": True})) as send:
            await alerts.alert_scheduled_run(self._session(run, model, [candidate]), run.id)
        alert = send.await_args.args[0]
        assert alert.outcome == alerts.KEPT
        assert alert.subject == (
            "Scheduled run of Churn was kept as a candidate; no version is live until someone promotes one"
        )
        assert alert.scores == ("Candidate v2 scores: rmse 7",)
        assert "live version" not in alert.text.lower()

    @pytest.mark.asyncio
    async def test_a_run_whose_version_is_the_active_one_sends_nothing(self):
        # The model had no Active version, so the run's version went live.
        flags = SimpleNamespace(is_enabled=AsyncMock(return_value=True))
        run = self._run("completed")
        version = SimpleNamespace(id=uuid4(), version_number=1, training_metrics={})
        model = SimpleNamespace(name="Churn", active_version_id=version.id)
        with patch("app.services.feature_flag.FeatureFlagService", return_value=flags), \
                patch.object(alerts, "send_alert", AsyncMock()) as send:
            await alerts.alert_scheduled_run(self._session(run, model, [version], version), run.id)
        send.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_two_train_nodes_on_a_fresh_model_went_live_and_send_nothing(self):
        # GEN-174: the run made its own v1 Active and kept v2; it went live, so
        # no alert may say "the live version stays live" about that v1.
        flags = SimpleNamespace(is_enabled=AsyncMock(return_value=True))
        run = self._run("completed")
        v1 = SimpleNamespace(id=uuid4(), version_number=1, training_metrics={"rmse": 1.0})
        v2 = SimpleNamespace(id=uuid4(), version_number=2, training_metrics={"rmse": 1.0})
        model = SimpleNamespace(name="Churn", active_version_id=v1.id)
        recipients = alerts.AlertRecipients(emails=["o@x.io"], slack_channel=None, slack_token=None)
        with patch("app.services.feature_flag.FeatureFlagService", return_value=flags), \
                patch.object(alerts, "load_recipients", AsyncMock(return_value=recipients)), \
                patch.object(alerts, "send_alert", AsyncMock()) as send:
            await alerts.alert_scheduled_run(self._session(run, model, [v1, v2], v1), run.id)
        send.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_every_candidate_a_run_kept_is_listed(self):
        flags = SimpleNamespace(is_enabled=AsyncMock(return_value=True))
        recipients = alerts.AlertRecipients(emails=["o@x.io"], slack_channel=None, slack_token=None)
        run = self._run("completed")
        live = SimpleNamespace(id=uuid4(), version_number=1, training_metrics={"rmse": 8.0})
        v2 = SimpleNamespace(id=uuid4(), version_number=2, training_metrics={"rmse": 7.0})
        v3 = SimpleNamespace(id=uuid4(), version_number=3, training_metrics={"rmse": 6.0})
        model = SimpleNamespace(name="Churn", active_version_id=live.id)
        with patch("app.services.feature_flag.FeatureFlagService", return_value=flags), \
                patch.object(alerts, "load_recipients", AsyncMock(return_value=recipients)), \
                patch.object(alerts, "send_alert", AsyncMock(return_value={"email": True})) as send:
            await alerts.alert_scheduled_run(self._session(run, model, [v2, v3], live), run.id)
        assert send.await_args.args[0].scores == (
            "Candidate v2 scores: rmse 7",
            "Candidate v3 scores: rmse 6",
            "Live version v1 scores: rmse 8",
        )

    @pytest.mark.asyncio
    async def test_the_run_versions_query_filters_by_run_model_stage_and_soft_delete(self):
        flags = SimpleNamespace(is_enabled=AsyncMock(return_value=True))
        run = self._run("completed")
        model = SimpleNamespace(name="Churn", active_version_id=uuid4())
        session = self._session(run, model)
        seen = []
        inner = session.execute

        async def execute(query):
            seen.append(str(query.compile(compile_kwargs={"literal_binds": False})))
            return await inner(query)

        session.execute = execute
        with patch("app.services.feature_flag.FeatureFlagService", return_value=flags), \
                patch.object(alerts, "send_alert", AsyncMock()):
            await alerts.alert_scheduled_run(session, run.id)
        where = seen[0].split("WHERE", 1)[1]
        for column in ("pipeline_run_id", "model_id", "stage", "is_deleted"):
            assert f"ml_model_versions.{column}" in where, column

    @pytest.mark.asyncio
    async def test_a_broken_alert_never_raises(self):
        flags = SimpleNamespace(is_enabled=AsyncMock(side_effect=RuntimeError("db gone")))
        with patch("app.services.feature_flag.FeatureFlagService", return_value=flags):
            assert await alerts.alert_scheduled_run(self._session(None, None), uuid4()) is None


class TestTaskWiring:
    @pytest.mark.asyncio
    async def test_an_alert_problem_never_fails_the_run(self):
        from app.tasks import ml_model_pipeline_tasks as tasks

        with patch("app.services.ml_run_alerts.alert_scheduled_run", AsyncMock(side_effect=ImportError("x"))):
            await tasks._alert_if_scheduled(True, "session", "run")  # no exception

    @pytest.mark.asyncio
    async def test_only_scheduled_runs_are_alerted(self):
        from app.tasks import ml_model_pipeline_tasks as tasks

        with patch("app.services.ml_run_alerts.alert_scheduled_run", AsyncMock()) as alert:
            await tasks._alert_if_scheduled(False, object(), uuid4())
            alert.assert_not_awaited()
            await tasks._alert_if_scheduled(True, "session", "run")
            alert.assert_awaited_once_with("session", "run")

    def test_the_alerts_settings_type_is_offered(self):
        from app.schemas.dynamic_form_schemas.app_settings_schemas import get_schema_for_type

        schema = get_schema_for_type(alerts.ALERT_SETTINGS_TYPE)
        assert [f.name for f in schema.fields] == ["email_recipients", "slack_channel", "app_link"]
        assert not any(f.required for f in schema.fields)


def test_ml_run_alerts_is_an_app_setting_type_the_api_and_database_accept():
    """AC9: saving the ML Run Alerts setting failed with 422 - the type was in
    the form schemas but not in AppSettingsType or the database constraint."""
    from typing import get_args

    from app.db.models.app_settings import AppSettingsModel
    from app.schemas.app_settings import AppSettingsCreate, AppSettingsType

    assert "MLRunAlerts" in get_args(AppSettingsType)
    created = AppSettingsCreate(
        name="Run alerts", type="MLRunAlerts", values={"emails": "a@example.com"}, is_active=1
    )
    assert created.type == "MLRunAlerts"
    constraint = next(c for c in AppSettingsModel.__table_args__ if getattr(c, "name", "") == "app_settings_type_check")
    assert "'MLRunAlerts'" in str(constraint.sqltext)
