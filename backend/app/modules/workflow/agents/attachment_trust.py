"""The attachment fields only the server may set, and the cleanup of what a caller sends.

A turn's attachments arrive in the caller's metadata. Some fields are the server's own
record of a file it resolved (where it is on disk, which storage holds it, its link); the
Agent, LLM Model and File Reader nodes read files based on them. Every route that hands
caller metadata to a workflow runs it through `strip_server_attachment_fields` first, so a
caller cannot make the server read a path or file of their choosing.
"""

from typing import Any, Dict, List, MutableMapping

ATTACHMENTS_KEY = "attachments"
SERVER_ATTACHMENT_KEYS = ("file_local_path", "file_url", "file_mime_type", "file_storage_provider")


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
    """For trusted runs only (evaluations, written by an admin): `input_data` with each
    attachment that names a File Manager file carrying the server's file fields, as a chat
    turn would have resolved it, so the File Reader, Agent and LLM Model nodes read it.

    Returns a copy; the given input (stored on the run) is left as it was. An attachment
    whose file is not found is passed on unresolved, so no node reads it.
    """
    attachments = input_data.get(ATTACHMENTS_KEY)
    if not isinstance(attachments, list) or not attachments:
        return input_data

    from app.dependencies.injector import injector
    from app.services.file_manager import FileManagerService

    file_service = injector.get(FileManagerService)
    resolved: List[Any] = []
    for attachment in attachments:
        if not isinstance(attachment, dict) or not attachment.get("file_id") or attachment.get("file_storage_provider"):
            resolved.append(attachment)
            continue
        try:
            file = await file_service.get_file_by_id(attachment["file_id"])
        except Exception:
            file = None
        if not file:
            resolved.append(attachment)
            continue
        attachment = {
            **attachment,
            "file_mime_type": file.mime_type,
            "file_storage_provider": file.storage_provider,
        }
        if file.storage_provider == "local":
            attachment["file_local_path"] = f"{file.storage_path}/{file.path}"
        resolved.append(attachment)
    return {**input_data, ATTACHMENTS_KEY: resolved}
