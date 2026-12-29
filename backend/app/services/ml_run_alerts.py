"""Alerts when a scheduled ML pipeline run ends as kept, stopped or failed (GEN-95).

Scope item 1.14. Nobody watches scheduled retrains, so a run that doesn't go
live tells the team by email and/or Slack. A run that went live sends nothing.

- Behind the ML redesign switch (``workflow.mlRedesign``), off by default.
- Recipients come from the tenant's "ML Run Alerts" App Setting: email
  addresses and a Slack channel. Slack uses the bot token of the tenant's
  active Slack App Setting.
- Outcomes: failed (the run failed, or its worker died), stopped (the run was
  cancelled; nothing cancels a pipeline run yet, so this is ready for when
  something does) and kept (the run finished but the live version stayed
  live). A run is kept when it completed with its version kept as a
  candidate, as a run does on a model with an Active version (GEN-174) or
  with a version waiting for its first promotion, or
  when the quality gate of item 1.5 records "kept_live" in the run's output.
  A kept alert shows the candidate's and the live version's scores.

Sending never fails or changes the run: every problem is logged and skipped.
"""

import html
import logging
import re
from dataclasses import dataclass
from typing import Any, Optional

from app.core.utils.encryption_utils import decrypt_key
from app.schemas.dynamic_form_schemas.app_settings_schemas import get_encrypted_fields_for_type
from app.services.feature_flag import ML_REDESIGN_FLAG

logger = logging.getLogger(__name__)

ALERT_SETTINGS_TYPE = "MLRunAlerts"
SLACK_SETTINGS_TYPE = "Slack"

FAILED = "failed"
STOPPED = "stopped"
KEPT = "kept"

_URL = re.compile(r"\b[a-z][a-z0-9+.-]*://\S+", re.IGNORECASE)
# A file path: only its base name goes out, so the reader still learns which
# file it was without the folders (which can name a tenant or a person).
_PATH = re.compile(r"(?:[A-Za-z]:)?(?:[\w.~-]*[/\\])+([\w.-]+)")
# Things that look like credentials: Slack/OpenAI/AWS-style keys, bearer
# tokens, key=value secrets and long opaque strings. A long string followed by
# a file extension is a file name, not a secret.
_SECRET = re.compile(
    r"(xox[a-z]-[\w-]+|sk-[\w-]{8,}|AKIA[0-9A-Z]{12,}|bearer\s+\S+"
    r"|(?:password|passwd|pwd|secret|token|api[_-]?key|key)\s*[=:]\s*\S+"
    r"|(?<![A-Za-z0-9_+=-])[A-Za-z0-9_+=-]{32,}(?![A-Za-z0-9_+=-])(?!\.[A-Za-z0-9]{1,8}\b))",
    re.IGNORECASE,
)
MAX_REASON = 200

_OUTCOME_LABELS = {
    FAILED: "failed",
    STOPPED: "was stopped",
    KEPT: "was kept as a candidate; the live version stays live",
}
_KEPT_NOTHING_LIVE = "was kept as a candidate; no version is live until someone promotes one"


@dataclass(frozen=True)
class AlertRecipients:
    emails: list[str]
    slack_channel: Optional[str]
    slack_token: Optional[str]
    app_link: Optional[str] = None

    @property
    def any(self) -> bool:
        return bool(self.emails) or bool(self.slack_channel and self.slack_token)


@dataclass(frozen=True)
class RunAlert:
    model_name: str
    outcome: str
    run_id: str
    reason: Optional[str]
    url: Optional[str]
    # Lines such as "Candidate v3 scores: ..." for a kept run.
    scores: tuple[str, ...] = ()
    # False when the model has no live version, so a kept run left nothing live.
    has_live_version: bool = True

    @property
    def subject(self) -> str:
        # One line: a header with a line break is refused by the mail library.
        name = " ".join(self.model_name.split())
        label = _OUTCOME_LABELS[self.outcome]
        if self.outcome == KEPT and not self.has_live_version:
            label = _KEPT_NOTHING_LIVE
        return f"Scheduled run of {name} {label}"

    @property
    def text(self) -> str:
        lines = [
            f"Model: {self.model_name}",
            f"Outcome: {self.outcome}",
            f"Run: {self.run_id}",
        ]
        if self.reason:
            lines.append(f"Why: {self.reason}")
        lines.extend(self.scores)
        if self.url:
            lines.append(f"Open the model: {self.url}")
        return f"{self.subject}.\n" + "\n".join(lines)

    @property
    def slack_text(self) -> str:
        """The text for Slack, where <, > and & make mentions and links."""
        return slack_escape(self.text)

    @property
    def html(self) -> str:
        return text_to_html(self.text)


def _output(execution_output: Any) -> dict:
    if not isinstance(execution_output, dict):
        return {}
    inner = execution_output.get("output")
    return inner if isinstance(inner, dict) else execution_output


def run_outcome(status: Any, execution_output: Any, kept_candidate: bool = False) -> Optional[str]:
    """The outcome to alert for, or None for a run that went live (or is still going).

    kept_candidate: the run completed with its version kept as a candidate,
    not made Active.
    """
    status = getattr(status, "value", status)
    if status == "failed":
        return FAILED
    if status == "cancelled":
        return STOPPED
    if status == "completed":
        if kept_candidate:
            return KEPT
        gate = _output(execution_output).get("quality_gate")
        if isinstance(gate, dict) and gate.get("decision") == "kept_live":
            return KEPT
    return None


# The metrics a Train Model node records, in the order they are shown.
_SCORE_ORDER = ("accuracy", "f1_score", "precision", "recall", "r2_score", "rmse", "mae", "mse")


def format_scores(metrics: Any) -> str:
    """A version's validation scores on one line, or "not scored". Scores made by
    cross-validation say so, since they don't compare with a validation split's."""
    if not isinstance(metrics, dict):
        return "not scored"
    parts = [
        f"{key} {metrics[key]:.4g}"
        for key in _SCORE_ORDER
        if isinstance(metrics.get(key), (int, float)) and not isinstance(metrics.get(key), bool)
    ]
    if not parts:
        return "not scored"
    scoring = metrics.get("scoring")
    by_cross_validation = isinstance(scoring, dict) and scoring.get("method") == "cross_validation"
    return ", ".join(parts) + (" (by cross-validation)" if by_cross_validation else "")


def _version_label(version: Any) -> str:
    number = getattr(version, "version_number", None)
    return f" v{number}" if isinstance(number, int) else ""


def kept_scores(candidates: Any, live: Any) -> tuple[str, ...]:
    """Each kept candidate's scores, then the live version's, for a kept alert."""
    if candidates is None:
        candidates = ()
    elif not isinstance(candidates, (list, tuple)):
        candidates = (candidates,)
    lines = [
        f"Candidate{_version_label(c)} scores: {format_scores(c.training_metrics)}" for c in candidates
    ]
    if live is not None:
        lines.append(f"Live version{_version_label(live)} scores: {format_scores(live.training_metrics)}")
    return tuple(lines)


def text_to_html(text: str) -> str:
    rows = "".join(f"<p>{html.escape(line)}</p>" for line in text.splitlines())
    return f"<div>{rows}</div>"


def slack_escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def safe_reason(text: Any) -> Optional[str]:
    """A short, redacted reason for a message that leaves the app.

    An error can carry connection strings, signed links, keys or data values,
    so only its first line goes out, with links and secret-looking values
    replaced; the full error stays on the run, behind the model's page.
    """
    first = next((line.strip() for line in str(text or "").splitlines() if line.strip()), "")
    if not first:
        return None
    cleaned = _SECRET.sub("[hidden]", _PATH.sub(r"\1", _URL.sub("[link]", first)))
    return cleaned if len(cleaned) <= MAX_REASON else cleaned[: MAX_REASON - 1] + "…"


def run_reason(outcome: str, error_message: Optional[str], execution_output: Any) -> Optional[str]:
    if outcome == KEPT:
        gate = _output(execution_output).get("quality_gate") or {}
        return safe_reason(gate.get("reason"))
    return safe_reason(error_message)


def web_app_base(app_link: Optional[str]) -> Optional[str]:
    base = (app_link or "").strip().rstrip("/")
    return base if base.lower().startswith(("http://", "https://")) else None


def model_page_url(app_link: Optional[str], model_id: Any) -> Optional[str]:
    """The model's page in the web app, if its address is set (http or https only)."""
    base = web_app_base(app_link)
    return f"{base}/ml-models/{model_id}" if base else None


def parse_emails(raw: Any) -> list[str]:
    if isinstance(raw, (list, tuple)):
        raw = ",".join(str(item) for item in raw)
    parts = str(raw or "").replace(";", ",").replace("\n", ",").split(",")
    return sorted({p.strip() for p in parts if "@" in p.strip()})


def active_values(rows: Any) -> dict:
    """The values of the most recently changed active setting."""
    active = [r for r in (rows or []) if getattr(r, "is_active", 0) == 1]
    if not active:
        return {}
    newest = max(active, key=lambda r: str(getattr(r, "updated_at", None) or getattr(r, "created_at", None) or ""))
    return newest.values if isinstance(newest.values, dict) else {}


async def _slack_token(app_settings_repo: Any) -> Optional[str]:
    """The active Slack setting's bot token; a problem here never stops email."""
    try:
        slack = active_values(await app_settings_repo.get_by_type(SLACK_SETTINGS_TYPE))
        token = str(slack.get("slack_bot_token") or "").strip() or None
        if token and "slack_bot_token" in get_encrypted_fields_for_type(SLACK_SETTINGS_TYPE):
            token = decrypt_key(token)
        return token
    except Exception:
        logger.warning("Scheduled run alert: could not read the Slack bot token", exc_info=True)
        return None


async def load_recipients(app_settings_repo: Any, values: Optional[dict] = None) -> AlertRecipients:
    if values is None:
        values = active_values(await app_settings_repo.get_by_type(ALERT_SETTINGS_TYPE))
    channel = str(values.get("slack_channel") or "").strip() or None
    token = await _slack_token(app_settings_repo) if channel else None
    return AlertRecipients(
        emails=parse_emails(values.get("email_recipients")),
        slack_channel=channel,
        slack_token=token,
        app_link=str(values.get("app_link") or "").strip() or None,
    )


async def send_email(alert: Any, recipients: AlertRecipients, email_service: Any) -> bool:
    result = await email_service.send(
        to=recipients.emails, subject=alert.subject, html_body=alert.html, text_body=alert.text
    )
    return bool((result or {}).get("sent"))


async def send_slack(alert: Any, recipients: AlertRecipients, slack_factory: Any) -> bool:
    connector = slack_factory(recipients.slack_token, recipients.slack_channel)
    await connector.sanitize_channel()
    await connector.send_slack_message(alert.slack_text)
    return True


async def send_alert(alert: RunAlert, recipients: AlertRecipients, email_service: Any, slack_factory: Any) -> dict:
    """Send by every configured channel; one failing doesn't stop the other."""
    sent = {"email": False, "slack": False}
    if recipients.emails:
        try:
            sent["email"] = await send_email(alert, recipients, email_service)
        except Exception:
            logger.warning("Scheduled run alert: email to %d recipient(s) failed", len(recipients.emails), exc_info=True)
    if recipients.slack_channel:
        if not recipients.slack_token:
            logger.warning("Scheduled run alert: a Slack channel is set but no active Slack App Setting has a bot token")
        else:
            try:
                sent["slack"] = await send_slack(alert, recipients, slack_factory)
            except Exception:
                logger.warning("Scheduled run alert: Slack message failed", exc_info=True)
    return sent


async def alert_scheduled_run(session: Any, run_id: Any) -> Optional[dict]:
    """Alert for a scheduled run that just ended, if its outcome calls for one."""
    try:
        from sqlalchemy import select

        from app.db.models.ml_model import MLModel, MLModelVersion
        from app.db.models.ml_model_pipeline import MLModelPipelineRun
        from app.modules.integration.slack import SlackConnector
        from app.repositories.app_settings import AppSettingsRepository
        from app.repositories.feature_flag import FeatureFlagRepository
        from app.services.app_settings import AppSettingsService
        from app.services.email import EmailService
        from app.services.feature_flag import FeatureFlagService

        if not await FeatureFlagService(FeatureFlagRepository(session)).is_enabled(ML_REDESIGN_FLAG):
            return None
        run = await session.get(MLModelPipelineRun, run_id, populate_existing=True)
        if run is None:
            return None
        # Read again: the pipeline task loaded the model before the run, and the
        # run's Train Model node may have made its version Active since.
        model = await session.get(MLModel, run.model_id, populate_existing=True)
        active_version_id = getattr(model, "active_version_id", None)
        # The versions this run registered and kept as candidates, beside the Active
        # one or on a model where nothing has been promoted yet. A run
        # with several Train Model nodes can register more than one; if it made
        # any of them Active it went live, and is not a kept run.
        candidates: list = []
        if getattr(getattr(run, "status", None), "value", getattr(run, "status", None)) == "completed":
            versions = await session.execute(
                select(MLModelVersion)
                .where(
                    MLModelVersion.pipeline_run_id == run.id,
                    MLModelVersion.model_id == run.model_id,
                    MLModelVersion.stage == "candidate",
                    MLModelVersion.is_deleted == 0,
                )
                .order_by(MLModelVersion.version_number)
            )
            mine = list(versions.scalars().all())
            if model is not None and not any(v.id == active_version_id for v in mine):
                candidates = mine
        outcome = run_outcome(run.status, run.execution_output, kept_candidate=bool(candidates))
        if outcome is None:
            return None
        app_settings_repo = AppSettingsRepository(session)
        recipients = await load_recipients(app_settings_repo)
        if not recipients.any:
            logger.info("Scheduled run %s %s, but no ML Run Alerts recipients are set", run_id, outcome)
            return None
        scores: tuple[str, ...] = ()
        if outcome == KEPT:
            live = await session.get(MLModelVersion, active_version_id, populate_existing=True) if active_version_id else None
            scores = kept_scores(candidates, live)
        alert = RunAlert(
            model_name=getattr(model, "name", None) or str(run.model_id),
            outcome=outcome,
            run_id=str(run.id),
            reason=run_reason(outcome, run.error_message, run.execution_output),
            url=model_page_url(recipients.app_link, run.model_id),
            scores=scores,
            has_live_version=active_version_id is not None,
        )
        email_service = EmailService(AppSettingsService(app_settings_repo))
        return await send_alert(alert, recipients, email_service, SlackConnector)
    except Exception:
        logger.warning("Scheduled run alert for run %s failed", run_id, exc_info=True)
        return None
