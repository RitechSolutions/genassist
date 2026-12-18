import os
import json
import base64
import logging
from google.cloud import recaptchaenterprise_v1
from google.oauth2 import service_account
from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException
from app.db.models import AgentModel
from typing import Optional


logger = logging.getLogger(__name__)

RECAPTCHA_ACTION = "genassist_chat"

GLOBAL_SVC_ACCOUNT_SETTING = "GCP_SVC_ACCOUNT"
AGENT_SVC_ACCOUNT_SETTING = "the agent's security setting gcp_svc_account"


def _service_account_credentials(value: Optional[str], setting: str):
    """
    Credentials from a base64-encoded service account JSON.

    Raises AppException (RECAPTCHA_MISCONFIGURED, 503) when the value is unset
    or empty, isn't base64, isn't a JSON object, or isn't a service account.
    The log names the setting to fix, never its value.
    """
    if not value or not value.strip():
        logger.error("reCAPTCHA is enabled but %s is not set", setting)
        raise AppException(error_key=ErrorKey.RECAPTCHA_MISCONFIGURED, status_code=503)
    try:
        info = json.loads(base64.b64decode(value.strip().encode("ascii")).decode("utf-8"))
        if not isinstance(info, dict):
            raise ValueError("the decoded JSON is not an object")
        return service_account.Credentials.from_service_account_info(info)
    except Exception as e:
        logger.error(
            "reCAPTCHA is enabled but %s is not a valid base64-encoded service account JSON (%s)",
            setting,
            type(e).__name__,
        )
        raise AppException(error_key=ErrorKey.RECAPTCHA_MISCONFIGURED, status_code=503) from None


def verify_recaptcha_token(
    token: str | None,
    agent: Optional[AgentModel] = None
) -> tuple[bool, float, str]:
    """
    Verify a reCAPTCHA Enterprise token.

    Args:
        token: The reCAPTCHA token from the frontend.
        agent: Optional AgentModel instance. If provided, uses agent-specific settings.
               Falls back to global settings if agent settings are None.

    Returns:
        Tuple of (is_valid, score, reason).
        - is_valid: True if token passes verification.
        - score: The risk score (0.0 = bot, 1.0 = human).
        - reason: Description of why verification failed (if applicable).
    """
    svc_account_setting = GLOBAL_SVC_ACCOUNT_SETTING

    # Use agent-specific settings if available, otherwise fall back to global
    if agent:
        # Get security settings from relationship
        security_settings = agent.security_settings if hasattr(agent, 'security_settings') else None
        
        if security_settings:
            # For boolean, check if security_settings has a value, otherwise use global
            if security_settings.recaptcha_enabled is not None:
                recaptcha_enabled = security_settings.recaptcha_enabled
            else:
                recaptcha_enabled = os.environ.get("RECAPTCHA_ENABLED")
            recaptcha_project_id = security_settings.recaptcha_project_id or os.environ.get("RECAPTCHA_PROJECT_ID")
            recaptcha_site_key = security_settings.recaptcha_site_key or os.environ.get("RECAPTCHA_SITE_KEY")
            recaptcha_min_score = security_settings.recaptcha_min_score or os.environ.get("RECAPTCHA_MIN_SCORE")
            gcp_svc_account_base64 = security_settings.gcp_svc_account or os.environ.get("GCP_SVC_ACCOUNT")
            svc_account_setting = (
                AGENT_SVC_ACCOUNT_SETTING if security_settings.gcp_svc_account else GLOBAL_SVC_ACCOUNT_SETTING
            )
        else:
            # No security settings, use global defaults
            recaptcha_enabled = os.environ.get("RECAPTCHA_ENABLED")
            recaptcha_project_id = os.environ.get("RECAPTCHA_PROJECT_ID")
            recaptcha_site_key = os.environ.get("RECAPTCHA_SITE_KEY")
            recaptcha_min_score = os.environ.get("RECAPTCHA_MIN_SCORE")
            gcp_svc_account_base64 = os.environ.get("GCP_SVC_ACCOUNT")
    else:
        recaptcha_enabled = os.environ.get("RECAPTCHA_ENABLED")
        recaptcha_project_id = os.environ.get("RECAPTCHA_PROJECT_ID")
        recaptcha_site_key = os.environ.get("RECAPTCHA_SITE_KEY")
        recaptcha_min_score = os.environ.get("RECAPTCHA_MIN_SCORE")
        gcp_svc_account_base64 = os.environ.get("GCP_SVC_ACCOUNT")
    
    # Convert enabled to boolean if it's a string
    if isinstance(recaptcha_enabled, str):
        recaptcha_enabled = recaptcha_enabled.lower() == "true"
    elif recaptcha_enabled is None:
        recaptcha_enabled = False
    
    # Checked before any other setting is read: with reCAPTCHA off, nothing
    # else (the service account included) is needed or looked at.
    if not recaptcha_enabled:
        return True, 1.0, "reCAPTCHA disabled"

    recaptcha_min_score = float(
        recaptcha_min_score) if recaptcha_min_score is not None else 0.5

    if not recaptcha_project_id or not recaptcha_site_key:
        logger.warning(
            "reCAPTCHA enabled but PROJECT_ID or SITE_KEY not configured")
        return True, 1.0, "reCAPTCHA not configured"

    # A missing or broken service account stops here with a clear error. It
    # must not reach the fail-open try below, or any made-up token would pass.
    credentials = _service_account_credentials(gcp_svc_account_base64, svc_account_setting)

    if not token:
        return False, 0.0, "No reCAPTCHA token provided"

    try:
        client = recaptchaenterprise_v1.RecaptchaEnterpriseServiceClient(
            credentials=credentials)

        event = recaptchaenterprise_v1.Event()
        event.site_key = recaptcha_site_key
        event.token = token

        assessment = recaptchaenterprise_v1.Assessment()
        assessment.event = event

        project_name = f"projects/{recaptcha_project_id}"

        request = recaptchaenterprise_v1.CreateAssessmentRequest()
        request.assessment = assessment
        request.parent = project_name

        response = client.create_assessment(request)

        # Check if token is valid
        if not response.token_properties.valid:
            reason = str(response.token_properties.invalid_reason)
            logger.warning(f"reCAPTCHA token invalid: {reason}")
            return False, 0.0, f"Invalid token: {reason}"

        # Check if the action matches
        if response.token_properties.action != RECAPTCHA_ACTION:
            logger.warning(
                f"reCAPTCHA action mismatch: expected '{RECAPTCHA_ACTION}', "
                f"got '{response.token_properties.action}'"
            )
            return False, 0.0, "Action mismatch"

        score = response.risk_analysis.score
        logger.info(f"reCAPTCHA score: {score}")

        # Check if score meets threshold
        if score < recaptcha_min_score:
            reasons = [str(r) for r in response.risk_analysis.reasons]
            logger.warning(
                f"reCAPTCHA score too low: {score}, reasons: {reasons}")
            return False, score, f"Score too low: {score}"

        return True, score, "Verified"

    except Exception as e:
        logger.exception(f"reCAPTCHA verification error: {e}")
        # Fail open to not block users if reCAPTCHA service is down
        return True, 0.5, f"Verification error: {str(e)}"
