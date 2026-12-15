"""Which version of each source file a scheduled sync loaded into a knowledge base."""

import logging
from typing import Any, Collection, Dict, Mapping, Optional

from sqlalchemy import select

from app.db.models.knowledge_base import KnowledgeBaseModel
from app.modules.data.load_result import stores_missed
from app.modules.data.manager import save_load_action

logger = logging.getLogger(__name__)

S3_LOADED_VERSIONS_KEY = "s3_scheduled_loaded_files"
SHAREPOINT_LOADED_VERSIONS_KEY = "sharepoint_scheduled_loaded_files"
SAVE_EVERY_LOADED_FILES = 25


async def save_loaded_versions(
    kb_service: Any,
    transactions: Any,
    started_kb: Any,
    key: str,
    versions: Dict[str, str],
    sync_fields: Optional[Mapping[str, Any]] = None,
) -> None:
    """Write the versions and the run's own fields onto the current KB row and commit, keeping changes saved since the run started."""
    try:
        await transactions.commit()
        row = await _current_kb_row(kb_service, started_kb.id)
        if row is not None:
            documents_outdated = save_load_action(started_kb, row) == "clear"
            versions_to_keep = {} if documents_outdated else versions
            row.extra_metadata = {**(row.extra_metadata or {}), key: versions_to_keep}
            for name, value in (sync_fields or {}).items():
                setattr(row, name, value)
            await kb_service.repository.update(row)
        await transactions.commit()
    except Exception as e:
        logger.warning(f"Could not save the sync result of KB {started_kb.id}: {e}")
        await transactions.rollback()


def sync_result_fields(synced_at: Any, succeeded: bool, last_file_date: Any = None) -> Dict[str, Any]:
    """The fields a scheduled run owns on the KB row; settings saved during the run are left as they are."""
    fields = {"last_synced": synced_at}
    if last_file_date is not None:
        fields["last_file_date"] = last_file_date
    if succeeded:
        fields["last_successful_sync"] = synced_at
    return fields


async def remove_emptied_file(
    rag_manager: Any, kb: Any, document_id: str, stored_document_ids: Collection[str], errors: list
) -> int:
    """Remove the stored text of a file with no text left at the source; the number of documents removed."""
    if document_id not in stored_document_ids:
        return 0
    try:
        failure = _delete_failure(await rag_manager.delete_document(kb, document_id))
    except Exception as e:
        failure = str(e) or type(e).__name__
    if failure:
        error_msg = f"Could not remove the old text of {document_id}, which has no text left: {failure}"
        logger.error(error_msg)
        errors.append(error_msg)
        return 0
    return 1


def _delete_failure(result: Optional[Mapping[str, bool]]) -> Optional[str]:
    """Why a delete did not remove the document from every store; None when it did."""
    if not result:
        return "no store answered"
    stores_kept = stores_missed(result)
    return f"still in {', '.join(stores_kept)}" if stores_kept else None


async def _current_kb_row(kb_service: Any, kb_id: Any) -> Optional[KnowledgeBaseModel]:
    """Re-read the KB row, locked for the write, so changes saved since the run started are kept."""
    stmt = (
        select(KnowledgeBaseModel)
        .where(KnowledgeBaseModel.id == kb_id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    return (await kb_service.repository.db.execute(stmt)).scalars().first()


class LoadedVersions:
    """The version each file was loaded at, so a file edited under the same name is loaded again."""

    def __init__(
        self,
        extra_metadata: Optional[Mapping[str, Any]],
        key: str,
        stored_document_ids: Collection[str],
        loaded_by_another_sync: Optional[Mapping[str, str]] = None,
    ):
        self._versions: Dict[str, str] = dict((extra_metadata or {}).get(key) or {})
        self._stored_document_ids = set(stored_document_ids)
        self._loaded_by_another_sync = dict(loaded_by_another_sync or {})

    def needs_loading(self, path: str, document_id: str, version: Optional[str]) -> bool:
        """True unless the knowledge base holds the file and it has not changed since this or another sync loaded it."""
        is_stored = document_id in self._stored_document_ids
        loaded_versions = (self._versions.get(path), self._loaded_by_another_sync.get(path))
        is_unchanged = version is not None and version in loaded_versions
        return not (is_stored and is_unchanged)

    def remember(self, path: str, version: Optional[str]) -> None:
        if version is None:
            self.forget(path)
            return
        self._versions[path] = version

    def forget(self, path: str) -> None:
        self._versions.pop(path, None)

    def versions_of(self, listed_paths: Collection[str]) -> Dict[str, str]:
        """The versions of the files still listed; files gone from the source are dropped."""
        listed = set(listed_paths)
        return {path: version for path, version in self._versions.items() if path in listed}
