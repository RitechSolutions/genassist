import pytest
from types import SimpleNamespace
from unittest.mock import AsyncMock, create_autospec, patch
from uuid import uuid4
from datetime import datetime
from app.services.app_settings import AppSettingsService
from app.repositories.app_settings import AppSettingsRepository
from app.schemas.app_settings import AppSettingsCreate, AppSettingsUpdate
from app.schemas.dynamic_form_schemas import APP_SETTINGS_SCHEMAS_DICT
from app.core.exceptions.exception_classes import AppException
from app.core.exceptions.error_messages import ErrorKey
from app.core.utils.encryption_utils import decrypt_key, encrypt_key
from app.db.models.app_settings import AppSettingsModel


@pytest.fixture
def mock_repository():
    return AsyncMock(spec=AppSettingsRepository)

@pytest.fixture
def app_settings_service(mock_repository):
    return AppSettingsService(mock_repository)

@pytest.fixture
def sample_app_setting_data():
    return {
        "name": "Test App Setting",
        "type": "Other",
        "values": {
            "test_key": "test_value",
            "another_key": "another_value"
        },
        "description": "description of the app settings",
        "is_active": 1
    }

@pytest.mark.asyncio
async def test_create_app_setting(app_settings_service, mock_repository, sample_app_setting_data):
    app_setting_create = AppSettingsCreate(**sample_app_setting_data)
    mock_model = create_autospec(AppSettingsModel, instance=True)
    mock_model.id = uuid4()
    for key, val in sample_app_setting_data.items():
        setattr(mock_model, key, val)
    mock_model.created_at = datetime.now()
    mock_model.updated_at = datetime.now()

    # Mock: no existing setting with same name and type
    mock_repository.get_by_type_and_name.return_value = None
    # Mock: create returns the new model
    mock_repository.create.return_value = mock_model

    result = await app_settings_service.create(app_setting_create)

    # The service checks for duplicates and validates/encrypts values
    mock_repository.get_by_type_and_name.assert_called_once_with(
        sample_app_setting_data["type"],
        sample_app_setting_data["name"]
    )
    mock_repository.create.assert_called_once()
    assert result.name == sample_app_setting_data["name"]
    assert result.type == sample_app_setting_data["type"]
    assert result.values == sample_app_setting_data["values"]

@pytest.mark.asyncio
async def test_get_app_setting_by_id_success(app_settings_service, mock_repository, sample_app_setting_data):
    setting_id = uuid4()
    mock_model = create_autospec(AppSettingsModel, instance=True)
    mock_model.id = setting_id
    for key, val in sample_app_setting_data.items():
        setattr(mock_model, key, val)
    mock_model.created_at = datetime.now()
    mock_model.updated_at = datetime.now()

    mock_repository.get_by_id.return_value = mock_model

    result = await app_settings_service.get_by_id(setting_id)

    mock_repository.get_by_id.assert_called_once_with(setting_id)
    assert result.id == setting_id
    assert result.name == sample_app_setting_data["name"]
    assert result.type == sample_app_setting_data["type"]
    assert result.values == sample_app_setting_data["values"]

@pytest.mark.asyncio
async def test_get_app_setting_by_id_not_found(app_settings_service, mock_repository):
    setting_id = uuid4()
    mock_repository.get_by_id.return_value = None

    with pytest.raises(AppException) as exc_info:
        await app_settings_service.get_by_id(setting_id)

    assert exc_info.value.error_key == ErrorKey.APP_SETTINGS_NOT_FOUND
    mock_repository.get_by_id.assert_called_once_with(setting_id)

@pytest.mark.asyncio
async def test_update_app_setting_success(app_settings_service, mock_repository, sample_app_setting_data):
    setting_id = uuid4()
    update_data = AppSettingsUpdate(
        values={"test_key": "updated_value", "another_key": "another_value"},
        is_active=0
    )

    # Mock existing setting
    mock_existing = create_autospec(AppSettingsModel, instance=True)
    mock_existing.id = setting_id
    mock_existing.type = sample_app_setting_data["type"]
    for key, val in sample_app_setting_data.items():
        setattr(mock_existing, key, val)

    # Mock updated setting
    mock_updated = create_autospec(AppSettingsModel, instance=True)
    mock_updated.id = setting_id
    mock_updated.name = sample_app_setting_data["name"]
    mock_updated.type = sample_app_setting_data["type"]
    mock_updated.values = update_data.values
    mock_updated.is_active = update_data.is_active
    mock_updated.description = sample_app_setting_data["description"]
    mock_updated.created_at = datetime.now()
    mock_updated.updated_at = datetime.now()

    mock_repository.get_by_id.return_value = mock_existing
    mock_repository.update.return_value = mock_updated

    result = await app_settings_service.update(setting_id, update_data)

    mock_repository.update.assert_called_once()
    assert result.values == update_data.values
    assert result.is_active == update_data.is_active

@pytest.mark.asyncio
async def test_delete_app_setting(app_settings_service, mock_repository):
    setting_id = uuid4()

    await app_settings_service.delete(setting_id)

    mock_repository.delete.assert_called_once_with(setting_id)


def _agent_options(schemas):
    return next(f for f in schemas["ConversationAlerts"]["fields"] if f["name"] == "agent_id")["options"]


@pytest.mark.asyncio
async def test_schemas_list_this_workspaces_agents_only():
    billing, returns = uuid4(), uuid4()
    service = AppSettingsService(SimpleNamespace(db=object(), get_by_type=AsyncMock(return_value=[])))
    with patch("app.services.app_settings.AgentRepository") as agent_repository:
        agent_repository.return_value.get_names = AsyncMock(
            side_effect=[[(billing, "Billing Assistant")], [(returns, "Returns Helper")]]
        )
        agent_repository.return_value.get_existing_ids = AsyncMock(return_value=[])
        first = await service.get_schemas()
        second = await service.get_schemas()

    assert _agent_options(first) == [{"label": "Billing Assistant", "value": str(billing)}]
    assert _agent_options(second) == [{"label": "Returns Helper", "value": str(returns)}]
    assert _agent_options(APP_SETTINGS_SCHEMAS_DICT) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("saved, extra", [
    (["hidden"], [{"label": "", "value": "hidden"}]),
    (["deleted"], []),
    (["visible"], []),
    (["visible", "hidden", "deleted"], [{"label": "", "value": "hidden"}]),
])
async def test_schemas_name_no_hidden_agent_but_tell_it_from_a_deleted_one(saved, extra):
    rows = [SimpleNamespace(values={"agent_id": agent_id}) for agent_id in saved]
    service = AppSettingsService(SimpleNamespace(db=object(), get_by_type=AsyncMock(return_value=rows)))

    async def existing(agent_ids):
        return sorted(agent_ids & {"visible", "hidden"})

    with patch("app.services.app_settings.AgentRepository") as agent_repository:
        agent_repository.return_value.get_names = AsyncMock(return_value=[("visible", "Billing Assistant")])
        agent_repository.return_value.get_existing_ids = existing
        schemas = await service.get_schemas()

    assert _agent_options(schemas) == [{"label": "Billing Assistant", "value": "visible"}, *extra]


@pytest.mark.asyncio
async def test_a_chat_alert_needs_the_target_of_its_own_channel(app_settings_service):
    alert = {"agent_id": "a1", "app_link": "https://ga.example.com"}

    with pytest.raises(AppException) as refused:
        await app_settings_service.validate_and_encrypt_values("ConversationAlerts", {**alert, "channel": "slack"})
    assert refused.value.status_code == 400
    assert "slack_channel" in refused.value.error_detail

    email = {**alert, "channel": "email", "email_recipients": "lead@example.com"}
    assert await app_settings_service.validate_and_encrypt_values("ConversationAlerts", email) == email


def _slack_row(**fields):
    now = datetime.now()
    return SimpleNamespace(**{"id": uuid4(), "name": "Slack", "type": "Slack", "description": None, "is_active": 1,
                              "created_at": now, "updated_at": now, **fields})


@pytest.mark.asyncio
async def test_saving_a_slack_setting_stores_no_readable_secret(app_settings_service, mock_repository):
    mock_repository.get_by_type_and_name.return_value = None
    mock_repository.create.side_effect = lambda dto: _slack_row(values=dto.values)

    await app_settings_service.create(AppSettingsCreate(
        name="Slack", type="Slack", is_active=1,
        values={"slack_bot_token": "xoxb-test", "slack_signing_secret": "sign-test"}))

    stored = mock_repository.create.await_args.args[0].values
    assert all(value.startswith("gAAAAA") for value in stored.values())
    assert {key: decrypt_key(value) for key, value in stored.items()} == {
        "slack_bot_token": "xoxb-test", "slack_signing_secret": "sign-test"}


@pytest.mark.asyncio
async def test_saving_a_slack_setting_unchanged_keeps_the_same_value(app_settings_service, mock_repository):
    values = {"slack_bot_token": encrypt_key("xoxb-test"), "slack_signing_secret": encrypt_key("sign-test")}
    mock_repository.get_by_id.return_value = _slack_row(values=values)
    mock_repository.update.side_effect = lambda id, dto: _slack_row(values=dto.values)

    await app_settings_service.update(uuid4(), AppSettingsUpdate(values=dict(values)))

    assert mock_repository.update.await_args.args[1].values == values


@pytest.mark.asyncio
async def test_a_slack_setting_saves_without_a_signing_secret(app_settings_service, mock_repository):
    mock_repository.get_by_type_and_name.return_value = None
    mock_repository.create.side_effect = lambda dto: _slack_row(values=dto.values)

    await app_settings_service.create(AppSettingsCreate(
        name="Slack", type="Slack", is_active=1, values={"slack_bot_token": "xoxb-test"}))

    assert list(mock_repository.create.await_args.args[0].values) == ["slack_bot_token"]
