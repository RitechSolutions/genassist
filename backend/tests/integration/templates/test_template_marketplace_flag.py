"""Template routes need the marketplace flag on; Withdraw, Delete and review answer without it."""
from uuid import uuid4

import pytest

FLAG = "feature.templateMarketplace"
TEMPLATES = "/api/genagent/templates"


@pytest.fixture
def admin_client(client, token):
    # The session client is shared with the API-key fixture, so set the admin session for these calls.
    saved = {name: client.headers.get(name) for name in ("Authorization", "X-API-Key")}
    client.headers.pop("X-API-Key", None)
    client.headers["Authorization"] = f"Bearer {token}"
    yield client
    for name, value in saved.items():
        if value is None:
            client.headers.pop(name, None)
        else:
            client.headers[name] = value


def _flag(client):
    return next(flag for flag in client.get("/api/feature-flags/").json() if flag["key"] == FLAG)


@pytest.fixture
def set_flag(admin_client):
    flag = _flag(admin_client)
    original = {"val": flag["val"], "is_active": flag["is_active"]}

    def update(**changes):
        response = admin_client.patch(f"/api/feature-flags/{flag['id']}", json=changes)
        assert response.status_code == 200, response.text

    yield update
    update(**original)


def test_a_new_database_has_the_flag_turned_off(admin_client):
    flag = _flag(admin_client)
    assert (flag["val"], flag["is_active"]) == ("false", 1)


@pytest.mark.parametrize("val, is_active", [("false", 1), ("true", 0)])
def test_template_calls_answer_403_while_the_flag_is_off(admin_client, set_flag, val, is_active):
    set_flag(val=val, is_active=is_active)
    missing = uuid4()
    calls = [
        ("GET", TEMPLATES, None),
        ("GET", f"{TEMPLATES}/{missing}", None),
        ("POST", f"{TEMPLATES}/{missing}/install", {}),
        ("POST", f"{TEMPLATES}/{missing}/publish", None),
        ("POST", f"{TEMPLATES}/from-agent", {"agent_id": str(uuid4()), "title": "Support"}),
    ]
    for method, path, body in calls:
        response = admin_client.request(method, path, json=body)
        assert response.status_code == 403, (method, path, response.text)
        assert response.json()["error_key"] == "TEMPLATE_MARKETPLACE_DISABLED"


def test_withdraw_delete_and_review_answer_while_the_flag_is_off(admin_client, set_flag):
    set_flag(val="false", is_active=1)
    missing = uuid4()
    calls = [
        ("POST", f"{TEMPLATES}/{missing}/unpublish", 404),
        ("DELETE", f"{TEMPLATES}/{missing}", 404),
        ("GET", f"{TEMPLATES}/review", 200),
        ("POST", f"{TEMPLATES}/review/{missing}/approve", 404),
        ("POST", f"{TEMPLATES}/review/{missing}/reject", 404),
        ("DELETE", f"{TEMPLATES}/review/{missing}", 404),
    ]
    for method, path, expected in calls:
        response = admin_client.request(method, path)
        assert response.status_code == expected, (method, path, response.text)


@pytest.fixture
def own_agent(admin_client):
    agent = admin_client.post(
        "/api/genagent/agents/configs",
        json={
            "name": "Flag agent",
            "description": "Agent saved as a template",
            "welcome_message": "Hello",
            "possible_queries": ["What can you do?"],
        },
    ).json()
    yield agent
    admin_client.delete(f"/api/genagent/agents/configs/{agent['id']}")


def test_a_shared_template_can_be_reviewed_and_withdrawn_while_the_flag_is_off(admin_client, set_flag, own_agent):
    set_flag(val="true", is_active=1)
    saved = admin_client.post(f"{TEMPLATES}/from-agent", json={"agent_id": own_agent["id"], "title": "Flag off"})
    assert saved.status_code == 201, saved.text
    template_id = saved.json()["id"]
    shared_id = admin_client.post(f"{TEMPLATES}/{template_id}/publish").json()["id"]

    set_flag(val="false", is_active=1)
    assert shared_id in [item["id"] for item in admin_client.get(f"{TEMPLATES}/review").json()]
    approved = admin_client.post(f"{TEMPLATES}/review/{shared_id}/approve")
    assert approved.status_code == 204, approved.text
    withdrawn = admin_client.post(f"{TEMPLATES}/{template_id}/unpublish")
    assert withdrawn.status_code == 204, withdrawn.text
    deleted = admin_client.delete(f"{TEMPLATES}/{template_id}")
    assert deleted.status_code == 204, deleted.text

    set_flag(val="true", is_active=1)
    assert admin_client.get(f"{TEMPLATES}/{shared_id}").status_code == 404
    assert admin_client.get(f"{TEMPLATES}/{template_id}").status_code == 404


def test_template_calls_answer_while_the_flag_is_on(admin_client, set_flag):
    set_flag(val="true", is_active=1)
    assert admin_client.get(TEMPLATES).status_code == 200
    assert admin_client.get(f"{TEMPLATES}/{uuid4()}").status_code == 404


def test_sign_in_is_checked_before_the_flag(admin_client, set_flag):
    set_flag(val="false", is_active=1)
    response = admin_client.get(TEMPLATES, headers={"Authorization": "Bearer not-a-token"})
    assert response.status_code == 401


def test_agent_list_items_say_whether_the_user_created_them(admin_client):
    items = admin_client.get("/api/genagent/agents/configs/list").json()["items"]
    assert items
    assert all(isinstance(item["is_mine"], bool) and "created_by" not in item for item in items)
