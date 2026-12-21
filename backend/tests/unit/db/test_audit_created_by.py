"""created_by / updated_by as the before_flush listener fills them, with and without a user"""

from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

import app.db.events  # noqa: F401  registers the listeners
import app.db.models  # noqa: F401  registers mappers for MessageIssueModel's relationship
import app.db.models.test_suite  # noqa: F401
from app.auth.utils import run_as_user, socket_user_id
from app.db.models.audit_log import AuditLogModel, field_changes
from app.db.models.message_issue import MessageIssueModel


@pytest.fixture
def session():
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        MessageIssueModel.__table__.create(connection)
        AuditLogModel.__table__.create(connection)
    with Session(engine) as session:
        yield session


@pytest.fixture
def as_user():
    """Run the block as `user_id` (None = no user, like a background job)."""
    tokens = []

    def _set(user_id):
        tokens.append(socket_user_id.set(user_id))

    yield _set
    for token in reversed(tokens):
        socket_user_id.reset(token)


def _issue(**fields):
    return MessageIssueModel(message_feedback_id=uuid4(), status="open", **fields)


def test_new_row_records_the_current_user(session, as_user):
    user = uuid4()
    as_user(user)
    issue = _issue()
    session.add(issue)
    session.flush()

    assert issue.created_by == user


def test_new_row_without_a_user_has_no_creator(session, as_user):
    as_user(None)
    issue = _issue()
    session.add(issue)
    session.flush()

    assert issue.created_by is None


def test_a_creator_set_by_the_code_is_kept_without_a_user(session, as_user):
    owner = uuid4()
    as_user(None)
    issue = _issue(created_by=owner)
    session.add(issue)
    session.flush()

    assert issue.created_by == owner


def test_the_current_user_wins_over_a_creator_sent_with_the_row(session, as_user):
    # A request can't name someone else as the creator.
    user, someone_else = uuid4(), uuid4()
    as_user(user)
    issue = _issue(created_by=someone_else)
    session.add(issue)
    session.flush()

    assert issue.created_by == user


def test_each_request_user_is_recorded_on_its_own_row(session, as_user):
    first, second = uuid4(), uuid4()
    as_user(first)
    a = _issue()
    session.add(a)
    session.flush()
    as_user(second)
    b = _issue()
    session.add(b)
    session.flush()

    assert (a.created_by, b.created_by) == (first, second)


def test_a_change_records_the_current_user(session, as_user):
    creator, editor = uuid4(), uuid4()
    as_user(creator)
    issue = _issue()
    session.add(issue)
    session.flush()
    as_user(editor)
    issue.status = "resolved"
    session.flush()

    assert issue.created_by == creator
    assert issue.updated_by == editor


def test_a_change_without_a_user_keeps_the_last_editor_and_is_still_audited(session, as_user):
    editor = uuid4()
    as_user(editor)
    issue = _issue()
    session.add(issue)
    session.flush()
    issue.status = "in_progress"
    session.flush()

    as_user(None)
    issue.status = "resolved"
    session.flush()

    assert issue.updated_by == editor
    assert issue.created_by == editor
    updates = session.execute(
        select(AuditLogModel).where(AuditLogModel.action_name == "Update")
    ).scalars().all()
    assert len(updates) == 2
    assert updates[-1].modified_by is None


def test_only_saves_that_write_a_column_are_audited(session, as_user):
    editor, other = uuid4(), uuid4()
    as_user(editor)
    issue = _issue()
    session.add(issue)
    session.flush()
    issue.status = "in_progress"
    session.flush()

    as_user(None)
    issue.status = "in_progress"
    session.flush()
    as_user(editor)
    issue.status = "in_progress"
    session.flush()
    as_user(other)
    issue.status = "in_progress"
    session.flush()

    updates = session.execute(
        select(AuditLogModel).where(AuditLogModel.action_name == "Update").order_by(AuditLogModel.id)
    ).scalars().all()
    assert [field_changes(u) for u in updates] == [
        {"status": ("open", "in_progress"), "updated_by": (None, str(editor))},
        {"updated_by": (str(editor), str(other))},
    ]


def test_a_background_job_credits_its_user_but_audits_no_person(session, as_user):
    # Rows a job writes record the user it runs for; audit rows don't claim
    # that user made the change.
    owner = uuid4()
    as_user(None)
    with run_as_user(owner):
        issue = _issue()
        session.add(issue)
        session.flush()
        issue.status = "resolved"
        session.flush()

    assert (issue.created_by, issue.updated_by) == (owner, owner)
    audits = session.execute(select(AuditLogModel)).scalars().all()
    assert {a.action_name for a in audits} == {"Insert", "Update"}
    assert all(a.modified_by is None for a in audits)


@pytest.fixture
def in_request_without_user():
    """A request with no logged-in user (for example a guest token)."""
    request_context = MagicMock()
    request_context.exists.return_value = True
    with patch("app.db.models.audit_log.context", request_context):
        yield


def test_a_request_without_a_user_cannot_set_the_creator(session, as_user, in_request_without_user):
    as_user(None)
    issue = _issue(created_by=uuid4())
    session.add(issue)
    session.flush()

    assert issue.created_by is None


def test_a_request_without_a_user_cannot_set_the_editor(session, as_user, in_request_without_user):
    as_user(None)
    issue = _issue()
    session.add(issue)
    session.flush()
    issue.status = "resolved"
    issue.updated_by = uuid4()
    session.flush()

    assert issue.updated_by is None
