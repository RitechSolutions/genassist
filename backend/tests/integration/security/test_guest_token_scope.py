"""A guest token is no sign-in, and single role-permission changes apply at once (GEN-182)."""
import secrets
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.services.auth import AuthService


@pytest.fixture
def as_caller(client):
    # The session client is shared with the API-key fixture, so set headers per call and restore them after.
    saved = {name: client.headers.get(name) for name in ("Authorization", "X-API-Key")}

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


@pytest.fixture
def admin_guest_token(as_caller, token):
    # A guest token issued through a key that belongs to the admin, as start would issue it
    admin_id = as_caller(token).get("/api/auth/me").json()["id"]
    return AuthService().create_guest_token(
        tenant_id="master", agent_id=str(uuid4()), conversation_id=str(uuid4()), user_id=str(admin_id)
    )


@pytest.mark.parametrize("path", ["/api/auth/me", "/api/feature-flags/", "/api/roles"])
def test_a_guest_token_is_no_sign_in(as_caller, admin_guest_token, path):
    assert as_caller(admin_guest_token).get(path).status_code == 401


def test_a_guest_token_cannot_be_exchanged_for_a_session(as_caller, admin_guest_token):
    response = as_caller().post("/api/auth/refresh_token", data={"refresh_token": admin_guest_token})
    assert response.status_code == 401
    assert "access_token" not in response.text


def test_an_api_key_sent_with_a_guest_token_signs_in_as_the_key(as_caller, admin_guest_token):
    key_only = as_caller(api_key="agent123").get("/api/conversations/in-progress/agent-info")
    both = as_caller(admin_guest_token, api_key="agent123").get("/api/conversations/in-progress/agent-info")
    assert both.status_code == key_only.status_code


def test_a_user_token_still_signs_in(as_caller, token):
    assert as_caller(token).get("/api/auth/me").status_code == 200


def _id_of(items, **match):
    return next(item["id"] for item in items if all(item.get(k) == v for k, v in match.items()))


@pytest.fixture
def role_holder(as_caller, token):
    # A user whose only role starts without permissions; removed again afterwards, even if setup fails
    role = as_caller(token).post("/api/roles", json={"name": f"gen182-{uuid4().hex[:8]}", "is_active": True}).json()
    user = None
    try:
        admin = as_caller(token)
        interactive = _id_of(admin.get("/api/user-type").json(), name="interactive")
        username, password = f"gen182{uuid4().hex[:8]}", secrets.token_urlsafe(12)
        user = admin.post("/api/user", json={
            "username": username, "email": f"{username}@example.com", "password": password,
            "is_active": 1, "user_type_id": interactive, "role_ids": [role["id"]],
        })
        assert user.status_code == 200, user.text
        signed_in = as_caller().post("/api/auth/token", data={"username": username, "password": password})
        yield SimpleNamespace(role_id=role["id"], token=signed_in.json()["access_token"])
    finally:
        admin = as_caller(token)
        if user is not None and user.status_code == 200:
            # Deleting a user is soft and a user needs a role, so move it to another role or ours stays in use
            operator = _id_of(admin.get("/api/roles").json(), name="operator")
            admin.put(f"/api/user/{user.json()['id']}", json={"role_ids": [operator]})
            admin.delete(f"/api/user/{user.json()['id']}")
        if "id" in role:
            removed = admin.delete(f"/api/roles/{role['id']}")
            assert removed.status_code in (200, 204), removed.text


def test_a_single_role_permission_change_applies_to_signed_in_users_at_once(as_caller, token, role_holder):
    read_role = _id_of(as_caller(token).get("/api/permissions").json(), name="read:role")

    assert as_caller(role_holder.token).get("/api/roles").status_code == 403

    link = as_caller(token).post("/api/role-permissions", json={"role_id": role_holder.role_id, "permission_id": read_role})
    assert link.status_code == 200, link.text
    try:
        assert as_caller(role_holder.token).get("/api/roles").status_code == 200
    finally:
        removed = as_caller(token).delete(f"/api/role-permissions/{link.json()['id']}")
    assert removed.status_code == 200
    assert as_caller(role_holder.token).get("/api/roles").status_code == 403
