"""The review page's call: a platform admin opens a submission waiting for review, with its design."""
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
def own_agent(admin_client, marketplace_on):
    agent = admin_client.post(
        AGENTS,
        json={
            "name": "Review agent",
            "description": "Agent saved as a template",
            "welcome_message": "Hello from the review test",
            "possible_queries": ["What can you do?"],
        },
    ).json()
    yield agent
    admin_client.delete(f"{AGENTS}/{agent['id']}")


@pytest.fixture
def own_template(admin_client, own_agent):
    saved = admin_client.post(f"{TEMPLATES}/from-agent", json={"agent_id": own_agent["id"], "title": "Support desk"})
    assert saved.status_code == 201, saved.text
    yield saved.json()["id"]
    # Deleting the template also withdraws whatever the test left in the review queue.
    admin_client.delete(f"{TEMPLATES}/{saved.json()['id']}")


def _submit(admin_client, template_id):
    submitted = admin_client.post(f"{TEMPLATES}/{template_id}/publish")
    assert submitted.status_code == 200, submitted.text
    return submitted.json()["id"]


def test_a_platform_admin_opens_a_submission_with_its_design(admin_client, own_template):
    pending = _submit(admin_client, own_template)

    opened = admin_client.get(f"{TEMPLATES}/review/{pending}")

    assert opened.status_code == 200, opened.text
    body = opened.json()
    assert (body["id"], body["title"], body["publish_status"]) == (pending, "Support desk", "pending")
    assert body["source_tenant"] == "master"
    assert "nodes" in body["graph"] and "edges" in body["graph"]
    assert body["agent_config"]["welcome_message"] == "Hello from the review test"
    # The rest of the template API still doesn't serve a submission.
    assert admin_client.get(f"{TEMPLATES}/{pending}").status_code == 404


def test_a_decided_or_withdrawn_submission_is_no_longer_open_for_review(admin_client, own_template):
    approved = _submit(admin_client, own_template)
    assert admin_client.post(f"{TEMPLATES}/review/{approved}/approve").status_code == 204
    assert admin_client.get(f"{TEMPLATES}/review/{approved}").status_code == 404

    assert admin_client.post(f"{TEMPLATES}/{own_template}/unpublish").status_code == 204
    rejected = _submit(admin_client, own_template)
    assert admin_client.post(f"{TEMPLATES}/review/{rejected}/reject", json={"reason": "Too broad"}).status_code == 204
    assert admin_client.get(f"{TEMPLATES}/review/{rejected}").status_code == 404

    withdrawn = _submit(admin_client, own_template)
    assert admin_client.post(f"{TEMPLATES}/{own_template}/unpublish").status_code == 204
    assert admin_client.get(f"{TEMPLATES}/review/{withdrawn}").status_code == 404


def test_callers_without_the_approve_permission_cannot_open_a_submission(admin_client, own_template):
    pending = _submit(admin_client, own_template)

    # The seeded agent key's role has no template permissions.
    as_key = admin_client.get(
        f"{TEMPLATES}/review/{pending}", headers={"Authorization": "", "X-API-Key": "agent123"}
    )
    assert as_key.status_code == 403, as_key.text

    signed_out = admin_client.get(f"{TEMPLATES}/review/{pending}", headers={"Authorization": ""})
    assert signed_out.status_code == 401, signed_out.text


def test_a_design_with_a_block_the_page_cannot_show_is_not_submitted(admin_client, own_agent, request):
    workflow = admin_client.get(f"{WORKFLOWS}/{own_agent['workflow_id']}").json()
    hidden = {"id": 7, "type": "pythonCodeNode", "position": {"x": 0, "y": 0}, "data": {"code": "result = 1"}}
    edited = {**workflow, "nodes": [*workflow["nodes"], hidden]}
    assert admin_client.put(f"{WORKFLOWS}/{workflow['id']}", json=edited).status_code == 200
    # Saved now, so the template has the hidden block.
    template_id = request.getfixturevalue("own_template")

    refused = admin_client.post(f"{TEMPLATES}/{template_id}/publish")

    assert (refused.status_code, refused.json()["error_key"]) == (400, "TEMPLATE_NODE_IDS_INVALID")
    card = next(item for item in admin_client.get(TEMPLATES).json() if item["id"] == template_id)
    assert card["publish_status"] is None
