"""Which attachment fields the workflow may trust, and how the server vouches for them.

A turn's attachments arrive in the caller's input. Some fields are the server's own record
of a file it resolved: where it is on disk, which storage holds it, its link
(`SERVER_ATTACHMENT_KEYS`). The Agent, LLM Model and File Reader nodes read files based on
them, so they are only trusted with a valid `file_signature`, which the server adds when it
resolves a file itself: a chat turn, for this conversation's own uploads
(`process_attachments_from_metadata`), and an evaluation run (`resolve_attachments_by_file_id`).

Every reader checks the signature (`is_server_resolved`), so caller-written fields are
ignored whichever route brought them in (chat, agent query, MCP tools, workflow execute or
test, webhooks, schedules) and whichever key path set them (`attachments`,
`__dict__.attachments`, ...). Routes that take caller metadata also drop those fields
(`strip_server_attachment_fields`), which keeps them out of stored input and logs.
"""

import hashlib
import hmac
import json
import secrets
from functools import lru_cache
from typing import Any, Dict, List, MutableMapping

ATTACHMENTS_KEY = "attachments"
SIGNATURE_KEY = "file_signature"
# The fields the signature covers: everything a reader uses to find or fetch the file.
_SIGNED_FIELDS = ("file_id", "file_local_path", "file_storage_provider", "file_url", "file_mime_type")
SERVER_ATTACHMENT_KEYS = ("file_local_path", "file_url", "file_mime_type", "file_storage_provider", SIGNATURE_KEY)


@lru_cache(maxsize=1)
def _signing_key() -> bytes:
    """A key derived from the server's FERNET_KEY, so every worker agrees on it (a paused
    turn may resume on another one). Without one, a key of this process's own: files are
    resolved and read in the same process, so only a resume elsewhere loses them."""
    from app.core.config.settings import settings

    secret = getattr(settings, "FERNET_KEY", None)
    if secret:
        return hmac.new(str(secret).encode("utf-8"), b"genassist:attachment-signature:v1", hashlib.sha256).digest()
    return secrets.token_bytes(32)


def _signature(attachment: Dict[str, Any]) -> str:
    payload = json.dumps([str(attachment.get(field) or "") for field in _SIGNED_FIELDS])
    return hmac.new(_signing_key(), payload.encode("utf-8"), hashlib.sha256).hexdigest()


def sign_attachment(attachment: Dict[str, Any]) -> Dict[str, Any]:
    """Marks an attachment the server itself resolved; set its file fields first."""
    attachment[SIGNATURE_KEY] = _signature(attachment)
    return attachment


def is_server_resolved(attachment: Any) -> bool:
    """The server resolved this attachment and its file fields are as it set them."""
    if not isinstance(attachment, dict):
        return False
    signature = attachment.get(SIGNATURE_KEY)
    return isinstance(signature, str) and hmac.compare_digest(signature, _signature(attachment))


def strip_server_attachment_fields(metadata: MutableMapping[str, Any]) -> List[Dict[str, Any]]:
    """Drops the server-only fields from the caller's attachments and returns the cleaned list.

    The server-only keys are removed from each attachment in place, and
    `metadata["attachments"]` keeps only its dict entries. Dotted keys under `attachments.`
    are removed too: the workflow state expands dotted keys, so they would set attachment
    fields around this check.
    """
    prefix = f"{ATTACHMENTS_KEY}."
    for key in [k for k in metadata if isinstance(k, str) and k.startswith(prefix)]:
        del metadata[key]

    if ATTACHMENTS_KEY not in metadata:
        return []
    raw = metadata[ATTACHMENTS_KEY]
    attachments = [attachment for attachment in (raw if isinstance(raw, list) else []) if isinstance(attachment, dict)]
    for attachment in attachments:
        for key in SERVER_ATTACHMENT_KEYS:
            attachment.pop(key, None)
    metadata[ATTACHMENTS_KEY] = attachments
    return attachments


async def resolve_attachments_by_file_id(input_data: Dict[str, Any]) -> Dict[str, Any]:
    """For evaluation runs: `input_data` with each attachment that names a File Manager file
    resolved and signed as a chat turn would have, so the File Reader, Agent and LLM Model
    nodes read it.

    Server fields written into the case are dropped first and never trusted. Returns a copy;
    the given input (stored on the run) is left as it was. An attachment whose file is not
    found goes on unresolved, so no node reads it.
    """
    attachments = input_data.get(ATTACHMENTS_KEY)
    if not isinstance(attachments, list) or not attachments:
        return input_data

    from app.dependencies.injector import injector
    from app.services.file_manager import FileManagerService

    file_service = injector.get(FileManagerService)
    resolved: List[Any] = []
    for attachment in attachments:
        if not isinstance(attachment, dict):
            resolved.append(attachment)
            continue
        attachment = {key: value for key, value in attachment.items() if key not in SERVER_ATTACHMENT_KEYS}
        file = None
        if attachment.get("file_id"):
            try:
                file = await file_service.get_file_by_id(attachment["file_id"])
            except Exception:
                file = None
        if not file:
            resolved.append(attachment)
            continue

        attachment["file_mime_type"] = file.mime_type
        attachment["file_storage_provider"] = file.storage_provider
        if file.storage_provider == "local":
            attachment["file_local_path"] = f"{file.storage_path}/{file.path}"
        else:
            # Images on S3, Azure or GCS reach the model by their link.
            try:
                attachment["file_url"] = await file_service.get_file_url(file)
            except Exception:
                pass
        resolved.append(sign_attachment(attachment))
    return {**input_data, ATTACHMENTS_KEY: resolved}
