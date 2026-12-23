import json
import uuid

from sqlalchemy import UUID, Column, DateTime, Index, Integer, String, Text, event
from sqlalchemy.ext.declarative import DeclarativeMeta
from sqlalchemy.inspection import inspect
from sqlalchemy.orm import Session, attributes
from starlette_context import context

from app.auth.utils import get_acting_user_id, get_current_user_id
from app.core.utils.date_time_utils import utc_now
from app.core.utils.sensitive_data_utils import redact_sensitive_substrings
from app.db.base import Base


# Define the AuditLog model
class AuditLogModel(Base):
    __tablename__ = "audit_log"
    __table_args__ = (Index("ix_audit_log_record_id_table_name", "record_id", "table_name"),)
    id = Column(Integer, primary_key=True)  # Autoincrementing integer ID
    table_name = Column(String(255), nullable=False)
    record_id = Column(UUID(as_uuid=True), nullable=False)
    action_name = Column(String(255), nullable=False)
    json_changes = Column(Text)
    modified_at = Column(DateTime(timezone=True), default=utc_now())
    modified_by = Column(UUID(as_uuid=True))  # Optional: User who made the change.


class AlchemyEncoder(json.JSONEncoder):
    def default(self, obj):
        if isinstance(obj.__class__, DeclarativeMeta):
            # Convert SQLAlchemy model to dictionary
            fields = {}
            for field in [
                x for x in dir(obj) if not x.startswith("_") and x != "metadata"
            ]:
                data = obj.__getattribute__(field)
                try:
                    json.dumps(data)
                    fields[field] = data
                except TypeError:
                    val = str(data)
                    if (
                        not val.startswith("<sqlalchemy.orm")
                        and not val.startswith("<app.models")
                        and not val.startswith("[<app.models")
                    ):
                        fields[field] = val

            return fields

        try:
            return json.JSONEncoder.default(self, obj)
        except Exception:
            return str(obj)


def _redact_if_sensitive(field_name: str, value):
    looking_fields = ["text", "message", "text_search", "body"]

    if field_name not in looking_fields:
        return value

    # For free-form text fields, preserve non-sensitive context and redact only
    # matching secret/PII substrings (email/JWT/etc).
    return redact_sensitive_substrings(value)

def _audit_snapshot_payload(instance) -> dict:
    """
    Snapshot payload for Insert/Delete.
    - Includes column values for non-sensitive fields (truncated/summarized)
    - Includes sensitive field keys with value \"[REDACTED]\"
    """
    inspected = inspect(instance, raiseerr=False)
    if inspected is None:
        return {"fields": [], "values": {}}

    field_names = sorted([c.key for c in inspected.mapper.column_attrs])

    values: dict[str, object] = {}
    for name in field_names:
        raw = stringify_value(getattr(instance, name))
        raw = _redact_if_sensitive(name, raw)

        if isinstance(raw, str):
            values[name] = raw
        elif isinstance(raw, (list, tuple)):
            # avoid large snapshots
            values[name] = {"type": "list", "len": len(raw)}
        elif isinstance(raw, dict):
            # avoid large snapshots
            values[name] = {"type": "dict", "keys": len(raw)}
        else:
            values[name] = raw

    return {"fields": field_names, "values": values}


def stringify_value(value):
    if value is None:
        return None
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value.__class__, DeclarativeMeta):
        return {
            c.key: stringify_value(getattr(value, c.key))
            for c in inspect(value).mapper.column_attrs
        }
    if isinstance(value, (list, tuple)):
        return [stringify_value(v) for v in value]
    try:
        json.dumps(value)  # scalars & built-ins
        return value
    except TypeError:
        return str(value)


def model_to_dict(obj) -> dict:
    """Return a dict with only column attributes, JSON-safe."""
    return {
        c.key: stringify_value(getattr(obj, c.key))
        for c in inspect(obj).mapper.column_attrs
    }


def field_changes(log: AuditLogModel) -> dict[str, tuple]:
    try:
        payload = json.loads(log.json_changes or "{}")
    except ValueError:
        return {}
    if not isinstance(payload, dict):
        return {}
    if log.action_name == "Insert":
        values = payload.get("values")
        return {field: (None, value) for field, value in values.items()} if isinstance(values, dict) else {}
    if log.action_name == "Update":
        return {
            field: (change.get("old"), change.get("new"))
            for field, change in payload.items()
            if isinstance(change, dict)
        }
    return {}


def _outside_request() -> bool:
    """True for seeds and background jobs. Only they may set created_by or
    updated_by themselves; in a request, whatever a client sent is replaced."""
    return not context.exists()


# Audit rows record get_acting_user_id(): the person behind the change, or
# None for a background job, even when the job runs as a user (run_as_user).

# Event listener for logging changes
@event.listens_for(Session, "before_flush")
def before_flush(session, flush_context, instances):
    for instance in session.new:

        if isinstance(
            instance, (AuditLogModel)
        ):  # Skip logging of AuditLog changes themselves
            continue
        if inspect(instance, raiseerr=False) is None:
            continue

        # The current user always wins, so a request can't name someone else.
        # Seeds and background jobs with no user keep a value the code set.
        current_user_id = get_current_user_id()
        keep_preset = (
            current_user_id is None
            and _outside_request()
            and getattr(instance, "created_by", None) is not None
        )
        if not keep_preset:
            instance.created_by = current_user_id

    for instance in session.dirty:
        if isinstance(
            instance, (AuditLogModel)
        ):  # Skip logging of AuditLog changes themselves
            continue
        if inspect(instance, raiseerr=False) is None:
            continue

        tablename = instance.__tablename__
        state = attributes.instance_state(instance)
        record_id = getattr(instance, "id")  # Get record ID
        # A background job with no user keeps the last editor; the audit row
        # below still records the change itself.
        current_user_id = get_current_user_id()
        if current_user_id is not None or not _outside_request():
            instance.updated_by = current_user_id
        # Checked after the stamp: a changed updated_by is a real UPDATE and keeps its row.
        if not session.is_modified(instance, include_collections=False):
            continue

        changes = {}
        column_keys = {c.key for c in inspect(instance).mapper.column_attrs}
        for key in state.attrs:
            if key.key not in column_keys:
                # Skip relationship/association attrs: get_history() on an
                # unloaded relationship triggers a lazy load during flush.
                continue
            history = attributes.get_history(instance, key.key)
            if history.has_changes():
                old_value = stringify_value(
                    history.deleted[0] if history.deleted else None
                )
                new_value = stringify_value(history.added[0] if history.added else None)

                if old_value != new_value:  # Only log if there's an actual change.
                    changes[key.key] = {
                        "old": _redact_if_sensitive(key.key, old_value),
                        "new": _redact_if_sensitive(key.key, new_value),
                    }

        audit_log = AuditLogModel(
            table_name=tablename,
            record_id=record_id,
            action_name="Update",
            json_changes=json.dumps(changes, cls=AlchemyEncoder),
            modified_at=utc_now(),
            modified_by=get_acting_user_id(),
        )
        session.add(audit_log)

    for instance in session.deleted:
        if isinstance(
            instance, (AuditLogModel)
        ):  # Avoid infinite recursion if you're deleting audit logs.
            continue
        if inspect(instance, raiseerr=False) is None:
            continue

        tablename = instance.__tablename__
        record_id = getattr(instance, "id")  # Get record ID
        payload = {"id": stringify_value(record_id), **_audit_snapshot_payload(instance)}

        # Log the deletion of the record
        audit_log = AuditLogModel(
            table_name=tablename,
            record_id=record_id,
            action_name="Delete",  # Special column to mark deletion
            json_changes=json.dumps(payload),
            modified_at=utc_now(),
            modified_by=get_acting_user_id(),
        )
        session.add(audit_log)


@event.listens_for(Session, "after_flush")
def after_flush(session, flush_context):
    for instance in session.new:

        if isinstance(
            instance, (AuditLogModel)
        ):  # Skip logging of AuditLog changes themselves
            continue
        if inspect(instance, raiseerr=False) is None:
            continue

        tablename = instance.__tablename__
        record_id = getattr(instance, "id")  # Get record ID
        payload = {"id": stringify_value(record_id), **_audit_snapshot_payload(instance)}

        audit_log = AuditLogModel(
            table_name=tablename,
            record_id=record_id,
            action_name="Insert",
            json_changes=json.dumps(payload),
            modified_at=utc_now(),
            modified_by=get_acting_user_id(),
        )
        session.add(audit_log)
