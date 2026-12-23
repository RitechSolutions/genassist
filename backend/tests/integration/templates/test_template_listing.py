"""A template's listing through the API: icon, tags within their limits, and a category matched whatever its case."""
import pytest

FLAG = "feature.templateMarketplace"
TEMPLATES = "/api/genagent/templates"
AGENTS = "/api/genagent/agents/configs"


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


@pytest.fixture
def marketplace_on(admin_client):
    flag = next(f for f in admin_client.get("/api/feature-flags/").json() if f["key"] == FLAG)
    original = {"val": flag["val"], "is_active": flag["is_active"]}
    admin_client.patch(f"/api/feature-flags/{flag['id']}", json={"val": "true", "is_active": 1})
    yield
    admin_client.patch(f"/api/feature-flags/{flag['id']}", json=original)


@pytest.fixture
def cleanup(admin_client):
    # Removes what the test made even when an assertion stops it early.
    made = {"agents": [], "templates": [], "shared": []}
    yield made
    for template_id in made["shared"]:
        admin_client.delete(f"{TEMPLATES}/review/{template_id}")
    for template_id in made["templates"]:
        admin_client.delete(f"{TEMPLATES}/{template_id}")
    for agent_id in made["agents"]:
        admin_client.delete(f"{AGENTS}/{agent_id}")


@pytest.fixture
def save(admin_client, marketplace_on, cleanup):
    agent = admin_client.post(
        AGENTS,
        json={
            "name": "Listing agent",
            "description": "Saved as a template",
            "welcome_message": "Hello",
            "possible_queries": ["What can you do?"],
        },
    ).json()
    cleanup["agents"].append(agent["id"])

    def _save(**listing):
        response = admin_client.post(f"{TEMPLATES}/from-agent", json={"agent_id": agent["id"], "title": "Desk", **listing})
        if response.status_code == 201:
            cleanup["templates"].append(response.json()["id"])
        return response

    return _save


def _listed(admin_client, template_id):
    return next(item for item in admin_client.get(TEMPLATES).json() if item["id"] == template_id)


def test_saving_keeps_the_icon_and_tidied_tags_and_matches_a_suggested_category(admin_client, save):
    saved = save(category="  customer   SUPPORT ", icon="Mail", tags=[" Refunds ", "refunds", "order   status", ""])
    assert saved.status_code == 201, saved.text
    listing = {key: saved.json()[key] for key in ("category", "icon", "tags")}
    assert listing == {"category": "Customer Support", "icon": "Mail", "tags": ["Refunds", "order status"]}

    listed = _listed(admin_client, saved.json()["id"])
    assert {key: listed[key] for key in listing} == listing


def test_a_template_saved_without_an_icon_or_tags_still_saves(admin_client, save):
    saved = save()
    assert saved.status_code == 201, saved.text
    assert (saved.json()["icon"], saved.json()["tags"], saved.json()["category"]) == (None, [], None)


@pytest.mark.parametrize(
    "tags, message",
    [
        (["one", "two", "three", "four", "five", "six"], "at most 5 tags"),
        (["x" * 25], "at most 24 characters"),
    ],
)
def test_the_server_refuses_tags_past_the_limits(admin_client, save, tags, message):
    before = len(admin_client.get(TEMPLATES).json())

    refused = save(tags=tags)

    assert refused.status_code == 422, refused.text
    assert message in refused.text
    assert len(admin_client.get(TEMPLATES).json()) == before


def test_a_new_category_takes_the_spelling_the_user_saved_first(admin_client, save):
    first = save(category="Field Service")
    second = save(category="FIELD   service")
    assert (first.status_code, second.status_code) == (201, 201), second.text
    assert second.json()["category"] == "Field Service"


def test_a_published_copy_keeps_the_listing_it_was_published_with(admin_client, save, cleanup):
    saved = save(category="Knowledge", icon="Zap", tags=["Onboarding"])
    assert saved.status_code == 201, saved.text

    shared = admin_client.post(f"{TEMPLATES}/{saved.json()['id']}/publish")
    assert shared.status_code == 200, shared.text
    cleanup["shared"].append(shared.json()["id"])
    assert admin_client.post(f"{TEMPLATES}/review/{shared.json()['id']}/approve").status_code == 204

    opened = admin_client.get(f"{TEMPLATES}/{shared.json()['id']}").json()
    assert (opened["category"], opened["icon"], opened["tags"], opened["is_global"]) == (
        "Knowledge",
        "Zap",
        ["Onboarding"],
        True,
    )
