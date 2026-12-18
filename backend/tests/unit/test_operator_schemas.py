"""Operator schemas: the 2-character name minimum applies to input only.

An agent's operator is named after the agent, and agent names have no minimum
length, so reads must accept a stored one-character name.
"""
from datetime import datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.schemas.operator import (
    OperatorCreate,
    OperatorListItem,
    OperatorRead,
    OperatorReadAfterCreate,
)


def _operator_row(first_name: str, last_name: str = "ai_agent") -> SimpleNamespace:
    now = datetime.now()
    return SimpleNamespace(
        id=uuid4(),
        first_name=first_name,
        last_name=last_name,
        avatar=None,
        user=SimpleNamespace(
            id=uuid4(),
            username=first_name,
            hashed_password="hash",
            email="abc123@genassist.ritech.io",
        ),
        created_at=now,
        updated_at=now,
        operator_statistics=None,
        latest_conversation_analysis=None,
        is_active=1,
    )


@pytest.mark.parametrize("schema", [OperatorRead, OperatorReadAfterCreate, OperatorListItem])
@pytest.mark.parametrize("first_name", ["f", ""])
def test_read_schemas_accept_short_stored_names(schema, first_name):
    read = schema.model_validate(_operator_row(first_name))
    assert read.first_name == first_name


def test_read_accepts_short_last_name():
    assert OperatorRead.model_validate(_operator_row("Jo", last_name="X")).last_name == "X"


def _create_payload(first_name: str, last_name: str) -> dict:
    return {
        "firstName": first_name,
        "lastName": last_name,
        "user": {"email": "jo@example.com"},
        "operator_statistics": {
            "positive": 0, "neutral": 0, "negative": 0, "totalCallDuration": "00:00:00", "callCount": 0,
        },
    }


@pytest.mark.parametrize("first_name,last_name", [("J", "Doe"), ("Jo", "D")])
def test_create_still_requires_two_characters(first_name, last_name):
    with pytest.raises(ValidationError, match="at least 2 characters"):
        OperatorCreate.model_validate(_create_payload(first_name, last_name))


def test_create_accepts_two_characters():
    created = OperatorCreate.model_validate(_create_payload("Jo", "Do"))
    assert (created.first_name, created.last_name) == ("Jo", "Do")
