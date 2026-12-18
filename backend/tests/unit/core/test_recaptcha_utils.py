"""verify_recaptcha_token: the service account is read only when reCAPTCHA is on,
and a missing or broken one gives a handled error that names the setting."""
import base64
import json
import logging
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.core.exceptions.error_messages import ErrorKey
from app.core.exceptions.exception_classes import AppException
from app.core.utils import recaptcha_utils
from app.core.utils.recaptcha_utils import RECAPTCHA_ACTION, verify_recaptcha_token

PLACEHOLDER = "your-base64-encoded-credentials"  # the old .env.example value
ENV_KEYS = ("RECAPTCHA_ENABLED", "RECAPTCHA_PROJECT_ID", "RECAPTCHA_SITE_KEY",
            "RECAPTCHA_MIN_SCORE", "GCP_SVC_ACCOUNT")


def _b64(obj) -> str:
    return base64.b64encode(json.dumps(obj).encode()).decode()


@pytest.fixture(scope="module")
def valid_svc_account() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    return _b64({
        "type": "service_account",
        "project_id": "p",
        "private_key_id": "k",
        "private_key": pem,
        "client_email": "svc@p.iam.gserviceaccount.com",
        "client_id": "1",
        "token_uri": "https://oauth2.googleapis.com/token",
    })


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in ENV_KEYS:
        monkeypatch.delenv(k, raising=False)


def _enable(monkeypatch, svc_account=None):
    monkeypatch.setenv("RECAPTCHA_ENABLED", "True")
    monkeypatch.setenv("RECAPTCHA_PROJECT_ID", "proj")
    monkeypatch.setenv("RECAPTCHA_SITE_KEY", "site")
    if svc_account is not None:
        monkeypatch.setenv("GCP_SVC_ACCOUNT", svc_account)


def _agent(**settings):
    defaults = dict(recaptcha_enabled=None, recaptcha_project_id=None, recaptcha_site_key=None,
                    recaptcha_min_score=None, gcp_svc_account=None)
    return SimpleNamespace(security_settings=SimpleNamespace(**{**defaults, **settings}))


def _assessment(valid=True, action=RECAPTCHA_ACTION, score=0.9):
    return SimpleNamespace(
        token_properties=SimpleNamespace(valid=valid, action=action, invalid_reason=""),
        risk_analysis=SimpleNamespace(score=score, reasons=[]),
    )


# --- reCAPTCHA off: the service account is never read -------------------------

@pytest.mark.parametrize("svc_account", [None, "", PLACEHOLDER, "e30=", "%%%not-base64%%%"])
@pytest.mark.parametrize("enabled", [None, "False", "false"])
def test_disabled_never_reads_service_account(monkeypatch, svc_account, enabled):
    if enabled is not None:
        monkeypatch.setenv("RECAPTCHA_ENABLED", enabled)
    if svc_account is not None:
        monkeypatch.setenv("GCP_SVC_ACCOUNT", svc_account)
    with patch.object(recaptcha_utils.base64, "b64decode") as decode:
        assert verify_recaptcha_token(None) == (True, 1.0, "reCAPTCHA disabled")
        assert verify_recaptcha_token("tok", agent=_agent()) == (True, 1.0, "reCAPTCHA disabled")
    decode.assert_not_called()


def test_agent_switch_off_wins_over_global_on_with_bad_account(monkeypatch):
    _enable(monkeypatch, PLACEHOLDER)
    agent = _agent(recaptcha_enabled=False, gcp_svc_account=PLACEHOLDER)
    assert verify_recaptcha_token(None, agent=agent) == (True, 1.0, "reCAPTCHA disabled")


def test_disabled_ignores_a_bad_min_score(monkeypatch):
    monkeypatch.setenv("RECAPTCHA_MIN_SCORE", "not-a-number")
    assert verify_recaptcha_token(None)[0] is True


# --- reCAPTCHA on, broken service account: clear, handled error ---------------

@pytest.mark.parametrize("svc_account", [
    PLACEHOLDER,                 # not base64 JSON
    "e30=",                      # {}: JSON, but not a service account
    _b64([1, 2]),                # JSON, but not an object
    base64.b64encode(b"\xff\xfe").decode(),  # not UTF-8
])
@pytest.mark.parametrize("token", [None, "tok"])
def test_enabled_with_invalid_global_account_raises_clear_error(monkeypatch, caplog, svc_account, token):
    _enable(monkeypatch, svc_account)
    with caplog.at_level(logging.ERROR, logger=recaptcha_utils.__name__):
        with pytest.raises(AppException) as exc:
            verify_recaptcha_token(token)
    assert exc.value.error_key == ErrorKey.RECAPTCHA_MISCONFIGURED
    assert exc.value.status_code == 503
    assert "GCP_SVC_ACCOUNT" in caplog.text
    assert svc_account not in caplog.text  # never log the secret


def test_enabled_with_invalid_agent_account_names_the_agent_setting(monkeypatch, caplog, valid_svc_account):
    _enable(monkeypatch, valid_svc_account)  # global is fine; the agent's own is not
    agent = _agent(gcp_svc_account=PLACEHOLDER)
    with caplog.at_level(logging.ERROR, logger=recaptcha_utils.__name__):
        with pytest.raises(AppException) as exc:
            verify_recaptcha_token("tok", agent=agent)
    assert exc.value.error_key == ErrorKey.RECAPTCHA_MISCONFIGURED
    assert "gcp_svc_account" in caplog.text and "agent" in caplog.text
    assert "GCP_SVC_ACCOUNT " not in caplog.text


def test_enabled_without_project_or_site_key_still_fails_open(monkeypatch):
    monkeypatch.setenv("RECAPTCHA_ENABLED", "True")
    monkeypatch.setenv("GCP_SVC_ACCOUNT", PLACEHOLDER)
    assert verify_recaptcha_token("tok") == (True, 1.0, "reCAPTCHA not configured")


@pytest.mark.parametrize("svc_account", [None, "", "  "])
@pytest.mark.parametrize("token", [None, "made-up-token"])
def test_enabled_with_unset_account_fails_closed(monkeypatch, caplog, svc_account, token):
    # Unset or empty (the .env.example default) must not let a made-up token
    # through the fail-open path: it is a misconfiguration, like a broken one.
    _enable(monkeypatch, svc_account)
    with patch.object(recaptcha_utils.recaptchaenterprise_v1, "RecaptchaEnterpriseServiceClient") as client_cls:
        with caplog.at_level(logging.ERROR, logger=recaptcha_utils.__name__):
            with pytest.raises(AppException) as exc:
                verify_recaptcha_token(token)
    assert exc.value.error_key == ErrorKey.RECAPTCHA_MISCONFIGURED
    assert exc.value.status_code == 503
    assert "GCP_SVC_ACCOUNT is not set" in caplog.text
    client_cls.assert_not_called()


def test_enabled_with_unset_agent_and_global_account_fails_closed(monkeypatch):
    _enable(monkeypatch, "")
    agent = _agent(recaptcha_project_id="proj", recaptcha_site_key="site")
    with pytest.raises(AppException) as exc:
        verify_recaptcha_token("made-up-token", agent=agent)
    assert exc.value.error_key == ErrorKey.RECAPTCHA_MISCONFIGURED


# --- reCAPTCHA on, valid service account: unchanged --------------------------

def test_enabled_with_valid_account_verifies_token(monkeypatch, valid_svc_account):
    _enable(monkeypatch, valid_svc_account)
    with patch.object(recaptcha_utils.recaptchaenterprise_v1, "RecaptchaEnterpriseServiceClient") as client_cls:
        client_cls.return_value = MagicMock(create_assessment=MagicMock(return_value=_assessment()))
        assert verify_recaptcha_token("tok") == (True, 0.9, "Verified")
    request = client_cls.return_value.create_assessment.call_args.args[0]
    assert request.parent == "projects/proj"
    assert request.assessment.event.token == "tok"
    assert request.assessment.event.site_key == "site"


def test_enabled_with_valid_account_rejects_low_score(monkeypatch, valid_svc_account):
    _enable(monkeypatch, valid_svc_account)
    with patch.object(recaptcha_utils.recaptchaenterprise_v1, "RecaptchaEnterpriseServiceClient") as client_cls:
        client_cls.return_value = MagicMock(create_assessment=MagicMock(return_value=_assessment(score=0.1)))
        is_valid, score, _ = verify_recaptcha_token("tok")
    assert (is_valid, score) == (False, 0.1)


def test_enabled_with_valid_account_and_no_token_is_rejected(monkeypatch, valid_svc_account):
    _enable(monkeypatch, valid_svc_account)
    assert verify_recaptcha_token(None) == (False, 0.0, "No reCAPTCHA token provided")


def test_agent_valid_account_is_used_over_broken_global(monkeypatch, valid_svc_account):
    _enable(monkeypatch, PLACEHOLDER)
    agent = _agent(gcp_svc_account=valid_svc_account)
    with patch.object(recaptcha_utils.recaptchaenterprise_v1, "RecaptchaEnterpriseServiceClient") as client_cls:
        client_cls.return_value = MagicMock(create_assessment=MagicMock(return_value=_assessment()))
        assert verify_recaptcha_token("tok", agent=agent)[2] == "Verified"
