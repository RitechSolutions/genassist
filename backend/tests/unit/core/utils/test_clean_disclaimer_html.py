"""Unit tests for disclaimer HTML cleaning."""

import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.api.v1.routes.conversations import _resolved_disclaimer_html, get_agent_chat_locales
from app.core.utils.html_utils import clean_disclaimer_html
from app.schemas.agent import AgentCreate, AgentRead, AgentUpdate

EDITOR_HTML = (
    'Responses are automated.<br>See our <a href="https://example.com/faq" target="_blank">FAQ</a> '
    '<span style="font-size: 14px">for details</span>. <b>Bold</b> <strong>strong</strong>'
)


def test_keeps_editor_formatting():
    cleaned = clean_disclaimer_html(EDITOR_HTML)

    assert "Responses are automated.<br>" in cleaned
    assert '<a href="https://example.com/faq" target="_blank" rel="noopener noreferrer">FAQ</a>' in cleaned
    assert '<span style="font-size:14px">for details</span>' in cleaned
    assert "<b>Bold</b>" in cleaned
    assert "<strong>strong</strong>" in cleaned


@pytest.mark.parametrize(
    "html, removed",
    [
        ('Hi<img src="x" onerror="alert(1)">', "onerror"),
        ("Hi<script>alert(1)</script>", "alert"),
        ('<a href="javascript:alert(1)">link</a>', "javascript:"),
        ('<a href="https://example.com" onclick="alert(1)">link</a>', "onclick"),
        ('<svg onload="alert(1)">x</svg>', "onload"),
        ('<iframe src="https://example.com"></iframe>', "iframe"),
        ('<span style="position: fixed; font-size: 12px">x</span>', "position"),
        ('<a href="https://example.com" target="_top">x</a>', "_top"),
    ],
)
def test_removes_code_and_unsupported_markup(html, removed):
    assert removed not in clean_disclaimer_html(html)


def test_keeps_plain_text_and_none():
    assert clean_disclaimer_html("Accuracy is not guaranteed.") == "Accuracy is not guaranteed."
    assert clean_disclaimer_html(None) is None


def test_agent_update_cleans_disclaimer():
    update = AgentUpdate(input_disclaimer_html='Note<img src="x" onerror="alert(1)">')

    assert update.input_disclaimer_html == "Note"


def test_agent_read_cleans_previously_saved_disclaimer():
    agent = AgentRead.model_validate(
        {
            "id": uuid4(),
            "operator_id": uuid4(),
            "workflow_id": uuid4(),
            "name": "Acme helper",
            "description": "Test agent",
            "welcome_message": "Hello",
            "possible_queries": [],
            "input_disclaimer_html": 'Note<img src="x" onerror="alert(1)">',
        }
    )

    assert agent.input_disclaimer_html == "Note"


def test_agent_create_cleans_disclaimer():
    agent = AgentCreate(
        name="Acme helper",
        description="Test agent",
        welcome_message="Hello",
        possible_queries=[],
        input_disclaimer_html='<a href="javascript:alert(1)">FAQ</a>',
    )

    assert "javascript:" not in agent.input_disclaimer_html
    assert "FAQ" in agent.input_disclaimer_html


class _TranslationsStub:
    def __init__(self, translated: dict[str, str]):
        self._translated = translated

    async def get_languages_for_prefix(self, prefix):
        return list(self._translated)

    async def resolve_many_for_lang(self, items, lang):
        resolved = dict(items)
        disclaimer_key = next(key for key in items if key.endswith(".input_disclaimer_html"))
        resolved[disclaimer_key] = self._translated.get(lang, items[disclaimer_key])
        return resolved


def _agent_with_disclaimer(disclaimer):
    return SimpleNamespace(
        id=uuid4(),
        operator_id=uuid4(),
        workflow_id=uuid4(),
        workflow=None,
        welcome_image=None,
        security_settings=None,
        name="Acme helper",
        description="Test agent",
        welcome_message="Hello",
        possible_queries=[],
        input_disclaimer_html=disclaimer,
    )


def test_resolved_disclaimer_helper_cleans_translation():
    resolved = {"agent.1.input_disclaimer_html": 'Hinweis<img src="x" onerror="alert(1)">'}

    assert _resolved_disclaimer_html(resolved, "agent.1") == "Hinweis"


@pytest.mark.asyncio
async def test_chat_locales_clean_translated_disclaimer():
    agent = _agent_with_disclaimer("Default note")
    request = SimpleNamespace(state=SimpleNamespace(agent=agent), headers={})
    translations = _TranslationsStub({"de": 'Hinweis<img src="x" onerror="alert(1)">'})

    response = await get_agent_chat_locales(request, translations_service=translations)

    locales = json.loads(response.body)["locales"]
    assert locales["de"]["input_disclaimer_html"] == "Hinweis"
    assert "onerror" not in response.body.decode()
