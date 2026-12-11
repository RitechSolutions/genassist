"""The template page's calls: which templates open, and the name a used template gives its agent."""
import uuid

import pytest

FLAG = "feature.templateMarketplace"
TEMPLATES = "/api/genagent/templates"
AGENTS = "/api/genagent/agents/configs"
WORKFLOWS = "/api/genagent/workflow"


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
    made = {"agents": [], "templates": []}
    yield made
    for agent_id in made["agents"]:
        admin_client.delete(f"{AGENTS}/{agent_id}")
    for template_id in made["templates"]:
        admin_client.delete(f"{TEMPLATES}/{template_id}")


@pytest.fixture
def own_template(admin_client, marketplace_on, cleanup):
    agent = admin_client.post(
        AGENTS,
        json={
            "name": "Template page agent",
            "description": "Agent saved as a template",
            "welcome_message": "Hello",
            "possible_queries": ["What can you do?"],
        },
    ).json()
    cleanup["agents"].append(agent["id"])
    saved = admin_client.post(f"{TEMPLATES}/from-agent", json={"agent_id": agent["id"], "title": "Support desk"})
    assert saved.status_code == 201, saved.text
    cleanup["templates"].append(saved.json()["id"])
    return saved.json()["id"]


def test_the_page_opens_the_users_own_and_approved_templates_only(admin_client, own_template):
    opened = admin_client.get(f"{TEMPLATES}/{own_template}")
    assert opened.status_code == 200, opened.text
    assert (opened.json()["title"], opened.json()["is_global"]) == ("Support desk", False)
    assert "nodes" in opened.json()["graph"]

    # A shared copy waiting for review, or rejected, stays closed even to the user who published it.
    pending = admin_client.post(f"{TEMPLATES}/{own_template}/publish").json()["id"]
    assert admin_client.get(f"{TEMPLATES}/{pending}").status_code == 404
    assert admin_client.post(f"{TEMPLATES}/{pending}/install", json={"name": "Early"}).status_code == 404
    admin_client.post(f"{TEMPLATES}/review/{pending}/reject", json={"reason": "Add a description"})
    assert admin_client.get(f"{TEMPLATES}/{pending}").status_code == 404

    approved = admin_client.post(f"{TEMPLATES}/{own_template}/publish").json()["id"]
    assert admin_client.post(f"{TEMPLATES}/review/{approved}/approve").status_code == 204
    shared = admin_client.get(f"{TEMPLATES}/{approved}")
    assert shared.status_code == 200, shared.text
    assert shared.json()["is_global"] is True

    assert admin_client.get(f"{TEMPLATES}/{uuid.uuid4()}").status_code == 404


def test_a_compact_agent_opens_and_installs_in_its_block_style(admin_client, marketplace_on, cleanup):
    created = admin_client.post(
        AGENTS,
        json={"name": "Compact agent", "description": "Compact", "welcome_message": "Hello", "possible_queries": []},
    )
    assert created.status_code == 200, created.text
    agent = created.json()
    cleanup["agents"].append(agent["id"])
    workflow = admin_client.get(f"{WORKFLOWS}/{agent['workflow_id']}").json()
    compact = {**workflow, "settings": {"nodeStyle": "compact"}}
    assert admin_client.put(f"{WORKFLOWS}/{workflow['id']}", json=compact).status_code == 200

    saved = admin_client.post(f"{TEMPLATES}/from-agent", json={"agent_id": agent["id"], "title": "Compact"})
    assert saved.status_code == 201, saved.text
    cleanup["templates"].append(saved.json()["id"])
    opened = admin_client.get(f"{TEMPLATES}/{saved.json()['id']}").json()
    assert opened["graph"]["settings"] == {"nodeStyle": "compact"}

    used = admin_client.post(f"{TEMPLATES}/{saved.json()['id']}/install", json={"name": "Compact copy"})
    assert used.status_code == 200, used.text
    cleanup["agents"].append(used.json()["agent_id"])
    installed = admin_client.get(f"{WORKFLOWS}/{used.json()['workflow_id']}").json()
    assert installed["settings"] == {"nodeStyle": "compact"}


def test_using_a_template_names_the_agent_as_typed(admin_client, own_template, cleanup):
    used = admin_client.post(f"{TEMPLATES}/{own_template}/install", json={"name": "  Billing desk  "})
    assert used.status_code == 200, used.text
    cleanup["agents"].append(used.json()["agent_id"])

    agent = admin_client.get(f"{AGENTS}/{used.json()['agent_id']}").json()
    assert (agent["name"], agent["is_active"]) == ("Billing desk", False)
