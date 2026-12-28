from typing import get_args

from app.db.models.app_settings import AppSettingsModel
from app.schemas.app_settings import AppSettingsCreate, AppSettingsType
from app.schemas.dynamic_form_schemas.app_settings_schemas import get_schema_for_type


def test_conversation_alerts_is_an_app_setting_type_the_api_and_database_accept():
    assert "ConversationAlerts" in get_args(AppSettingsType)
    created = AppSettingsCreate(
        name="Hostile chat alerts", type="ConversationAlerts", values={"agent_id": ""}, is_active=1
    )
    assert created.type == "ConversationAlerts"
    constraint = next(c for c in AppSettingsModel.__table_args__ if getattr(c, "name", "") == "app_settings_type_check")
    assert "'ConversationAlerts'" in str(constraint.sqltext)


def test_the_setting_offers_its_fields():
    schema = get_schema_for_type("ConversationAlerts")
    assert schema is not None
    assert {f.name: f.required for f in schema.fields} == {
        "agent_id": True,
        "hostility_limit": False,
        "slack_channel": False,
        "email_recipients": False,
        "app_link": True,
    }
