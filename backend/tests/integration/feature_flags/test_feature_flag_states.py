"""A role other than admin reads which features are on, but still cannot list or manage flags (GEN-145)."""
import pytest

from app.db.seed.seed_data_config import seed_test_data

FLAGS = "/api/feature-flags"
TEMPLATE_FLAG = "feature.templateMarketplace"


@pytest.fixture(scope="module")
def supervisor_token(client):
    credentials = {
        "username": seed_test_data.supervisor_username,
        "password": seed_test_data.supervisor_password,
    }
    response = client.post("/api/auth/token", data=credentials)
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


@pytest.fixture
def signed_in(client):
    # The session client is shared with the API-key fixture, so set the session per call and restore it after.
    saved = {name: client.headers.get(name) for name in ("Authorization", "X-API-Key")}
    client.headers.pop("X-API-Key", None)

    def use(token=None, api_key=None):
        client.headers.pop("Authorization", None)
        client.headers.pop("X-API-Key", None)
        if token:
            client.headers["Authorization"] = f"Bearer {token}"
        if api_key:
            client.headers["X-API-Key"] = api_key
        return client

    yield use
    for name, value in saved.items():
        if value is None:
            client.headers.pop(name, None)
        else:
            client.headers[name] = value


def _admin_flags(client):
    response = client.get(f"{FLAGS}/")
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def set_template_flag(signed_in, token):
    flag = next(f for f in _admin_flags(signed_in(token)) if f["key"] == TEMPLATE_FLAG)
    original = {"val": flag["val"], "is_active": flag["is_active"]}

    def update(**changes):
        response = signed_in(token).patch(f"{FLAGS}/{flag['id']}", json=changes)
        assert response.status_code == 200, response.text

    yield update
    update(**original)


def test_a_role_other_than_admin_reads_the_same_states_as_the_admin(signed_in, token, supervisor_token):
    admin_view = {f["key"]: (f["val"], f["is_active"]) for f in _admin_flags(signed_in(token))}

    response = signed_in(supervisor_token).get(f"{FLAGS}/states")

    assert response.status_code == 200, response.text
    states = response.json()
    assert all(set(state) == {"key", "val", "is_active"} for state in states)
    assert {s["key"]: (s["val"], s["is_active"]) for s in states} == admin_view
    assert TEMPLATE_FLAG in admin_view


@pytest.mark.parametrize("val, is_active", [("true", 1), ("false", 1), ("true", 0)])
def test_states_follow_the_switch(signed_in, supervisor_token, set_template_flag, val, is_active):
    set_template_flag(val=val, is_active=is_active)

    states = signed_in(supervisor_token).get(f"{FLAGS}/states").json()

    assert next(s for s in states if s["key"] == TEMPLATE_FLAG) == {
        "key": TEMPLATE_FLAG, "val": val, "is_active": is_active,
    }


def test_a_role_other_than_admin_still_cannot_list_create_change_or_delete_flags(
    signed_in, token, supervisor_token
):
    flag_id = _admin_flags(signed_in(token))[0]["id"]
    calls = [
        ("GET", f"{FLAGS}/", None),
        ("GET", f"{FLAGS}/{flag_id}", None),
        ("POST", f"{FLAGS}/", {"key": "gen145.check", "val": "true", "is_active": 1}),
        ("PATCH", f"{FLAGS}/{flag_id}", {"val": "true"}),
        ("DELETE", f"{FLAGS}/{flag_id}", None),
    ]
    client = signed_in(supervisor_token)
    for method, path, body in calls:
        response = client.request(method, path, json=body)
        assert response.status_code == 403, (method, path, response.text)


def test_states_need_a_signed_in_user(signed_in):
    assert signed_in(None).get(f"{FLAGS}/states").status_code == 401


def test_an_api_key_cannot_read_states(signed_in):
    # API keys can sit in public pages (the chat widget), so they get no states; 403 means the key was accepted.
    response = signed_in(api_key="agent123").get(f"{FLAGS}/states")
    assert response.status_code == 403, response.text
