import logging
from datetime import datetime, timezone
from typing import Optional
from uuid import UUID

from celery import shared_task
from croniter import CroniterBadCronError, croniter

from app.core.observability.datadog_observability import datadog_observability
from app.core.utils.encryption_utils import decrypt_key
from app.db.transaction_manager import TransactionManager
from app.dependencies.injector import injector
from app.modules.data.load_result import (
    SUCCESSFUL_SYNC_STATUSES,
    article_sync_outcome,
    ensure_has_text,
    has_text,
    load_document,
)
from app.modules.data.manager import AgentRAGServiceManager
from app.modules.data.scheduled_sync_files import (
    SAVE_EVERY_LOADED_FILES,
    SHAREPOINT_LOADED_VERSIONS_KEY,
    LoadedVersions,
    remove_emptied_file,
    save_loaded_versions,
    sync_result_fields,
)
from app.modules.data.utils import FileTextExtractor
from app.modules.integration.office365_connector import Office365Connector
from app.services.agent_knowledge import KnowledgeBaseService
from app.services.app_settings import AppSettingsService
from app.services.datasources import DataSourceService
from app.tasks.base import run_async_in_celery

logger = logging.getLogger(__name__)


# ------------------------------ Helpers --------------------------------- #
def _compute_next_run(cron_expr: Optional[str], last_synced: Optional[datetime]) -> Optional[datetime]:
    """
    Validate cron expression and compute the next run as a datetime.
    Returns None if invalid.
    """
    if not cron_expr or not isinstance(cron_expr, str):
        return None
    expr = cron_expr.strip()
    try:
        if not croniter.is_valid(expr):
            raise CroniterBadCronError(f"Invalid cron: {expr!r}")
        if last_synced is None:
            return datetime.now(timezone.utc)
        start = last_synced
        it = croniter(expr, start_time=start)
        return it.get_next(datetime)  # get a datetime directly
    except Exception as e:
        logger.error(f"Cron invalid -> {expr!r}: {e}")
        return None


def _document_id(kb_id, file_path: str) -> str:
    return f"KB:{kb_id}#{file_path}"


def _sharepoint_file_version(file_info: dict) -> Optional[str]:
    """What a listed file looked like; None when SharePoint gave no modified date."""
    last_modified = file_info.get("last_modified")
    if not last_modified:
        return None
    return f"{last_modified}|{file_info.get('size')}|{file_info.get('ctag')}"

# ------------------------------ Task entrypoints --------------------------------- #


@shared_task
def import_sharepoint_files_to_kb():
    result = run_async_in_celery(
        import_sharepoint_files_to_kb_async_with_scope(),
        timeout=45 * 60,
        task_name="import_sharepoint_files_to_kb",
    )
    datadog_observability.tag_kb_sync("sharepoint", result)
    return result


async def import_sharepoint_files_to_kb_async_with_scope():
    """Wrapper to run SharePoint import for all tenants"""
    from app.tasks.base import run_task_with_tenant_support
    return await run_task_with_tenant_support(
        import_sharepoint_files_to_kb_async,
        "SharePoint file import"
    )


async def import_sharepoint_files_to_kb_async(kb_id: Optional[UUID] = None):
    logger.info("Starting SharePoint file import...")

    # AgentRAGService is now created on-demand per knowledge base
    kb_service = injector.get(KnowledgeBaseService)
    rag_manager = injector.get(AgentRAGServiceManager)
    app_settings_service = injector.get(AppSettingsService)

    if kb_id:
        kb_list = [await kb_service.get_by_id(kb_id)]
    else:
        kb_list = [kb for kb in await kb_service.get_all(sync_active=True) if kb.sync_source_id]

    processed_ds = 0
    kbs_failed = 0
    files_added_tot = 0
    files_deleted_tot = 0
    errors = []

    for kb in kb_list:
        try:
            if not kb.sync_active or not kb.sync_source_id:
                continue

            ds = await injector.get(DataSourceService).get_by_id(kb.sync_source_id, True)
            if not ds or ds.source_type.lower() != "o365":
                continue

            # Get app_settings_id from data source connection_data
            conn_data = ds.connection_data
            app_settings_id = conn_data.get("app_settings_id")
            if not app_settings_id:
                msg = f"{kb.id} app_settings_id not found in data source"
                logger.warning(msg)
                errors.append(msg)
                kbs_failed += 1
                continue

            # Get Microsoft credentials from app settings by ID
            try:
                app_settings = await app_settings_service.get_by_id(UUID(app_settings_id))
                values = app_settings.values if isinstance(
                    app_settings.values, dict) else {}
                o365_client_id = values.get("microsoft_client_id")
                o365_client_secret = values.get("microsoft_client_secret")
                o365_tenant_id = values.get("microsoft_tenant_id")

                # Decrypt client_secret
                if o365_client_secret:
                    o365_client_secret = decrypt_key(o365_client_secret)

                if not o365_client_id or not o365_client_secret or not o365_tenant_id:
                    msg = f"{kb.id} Microsoft credentials incomplete in app settings"
                    logger.warning(msg)
                    errors.append(msg)
                    kbs_failed += 1
                    continue
            except Exception as e:
                msg = f"{kb.id} failed to get app settings: {str(e)}"
                logger.error(msg)
                errors.append(msg)
                kbs_failed += 1
                continue

            # ---- schedule gate ----
            expr = (kb.sync_schedule or "").strip()
            next_run_time = _compute_next_run(expr, kb.last_synced)
            if not next_run_time:
                msg = f"{kb.id} invalid cron: {expr!r}"
                logger.warning(msg)
                errors.append(msg)
                kbs_failed += 1
                continue

            now = datetime.now(timezone.utc)
            if now < next_run_time:
                # Not yet time to run
                continue

            # ---- SharePoint client ----
            try:
                sp_client = Office365Connector(
                    sharepoint_url=kb.urls[0] if kb.urls else "",
                    client_id=o365_client_id,
                    tenant_id=o365_tenant_id,
                    client_secret=o365_client_secret,
                    refresh_token=conn_data["refresh_token"],
                    redirect_uri=conn_data["redirect_uri"],
                )
            except Exception as e:
                logger.error(f"Failed to initialize SharePoint client: {e}")
                errors.append(f"{kb.id} SharePoint init failed: {str(e)}")
                kbs_failed += 1
                continue

            # ---- enumerate files ----
            try:
                result = await sp_client.list_files()
            except Exception as e:
                logger.error(f"Failed to list files: {e}")
                errors.append(f"{kb.id} file listing failed: {str(e)}")
                kbs_failed += 1
                continue

            # Get existing documents using simplified manager
            existing_files = await rag_manager.get_document_ids(kb)
            errors_before, files_added_before = len(errors), files_added_tot

            listed_files = result.get("files", [])
            loaded_versions = LoadedVersions(kb.extra_metadata, SHAREPOINT_LOADED_VERSIONS_KEY, existing_files)
            listed_paths = [f["path"] for f in listed_files]
            listed_document_ids = {_document_id(kb.id, path) for path in listed_paths}
            new_files = [
                f
                for f in listed_files
                if loaded_versions.needs_loading(f["path"], _document_id(kb.id, f["path"]), _sharepoint_file_version(f))
            ]

            deleted_files = [existing for existing in existing_files if existing not in listed_document_ids]

            # ---- delete removed files ----
            for filename in deleted_files:
                try:
                    await rag_manager.delete_document(kb, filename)
                    files_deleted_tot += 1
                except Exception as e:
                    logger.error(f"Delete failed {filename}: {e}")
                    errors.append(f"Delete failed {filename}: {str(e)}")

            # ---- add new files ----
            for file_info in new_files:
                try:
                    loaded_versions.forget(file_info["path"])
                    file_content = await sp_client.download_file(file_info["id"])
                    if len(file_content) == 0:
                        logger.warning(
                            f"File {file_info.get('name', '')} has no content, skipping...")
                        files_deleted_tot += await remove_emptied_file(
                            rag_manager, kb, _document_id(kb.id, file_info["path"]), existing_files, errors
                        )
                        continue

                    # Use the filename's suffix to indentify the type (e.g., .docx)
                    extracted_text = FileTextExtractor().extract_from_bytes(
                        filename=file_info.get("name", ""),
                        content=file_content,
                    )

                    # add doc to RAG
                    doc_id = _document_id(kb.id, file_info["path"])
                    metadata = {
                        "name": file_info.get("name", ""),
                        "description": f"Imported from SharePoint: {file_info.get('path', '')}",
                        "kb_id": str(kb.id),
                    }

                    document_name = file_info.get("name", doc_id)
                    if not has_text(extracted_text):
                        files_deleted_tot += await remove_emptied_file(rag_manager, kb, doc_id, existing_files, errors)
                    ensure_has_text(extracted_text, document_name)
                    warning = await load_document(rag_manager, kb, doc_id, extracted_text, metadata, document_name)
                    if warning:
                        errors.append(warning)
                    else:
                        loaded_versions.remember(file_info["path"], _sharepoint_file_version(file_info))
                    files_added_tot += 1
                    if (files_added_tot - files_added_before) % SAVE_EVERY_LOADED_FILES == 0:
                        await save_loaded_versions(
                            kb_service, injector.get(TransactionManager), kb, SHAREPOINT_LOADED_VERSIONS_KEY,
                            loaded_versions.versions_of(listed_paths),
                        )

                except Exception as e:
                    logger.error(
                        f"Error processing {file_info.get('path', '<unknown>')}: {e}")
                    errors.append(
                        f"Error processing {file_info.get('path', '<unknown>')}: {str(e)}")

            # ---- update KB sync timestamps ----
            sync_status, _ = article_sync_outcome(
                len(new_files),
                files_added_tot - files_added_before,
                errors[errors_before:],
                had_articles=bool(existing_files),
            )
            synced_at = datetime.now(timezone.utc)
            await save_loaded_versions(
                kb_service, injector.get(TransactionManager), kb, SHAREPOINT_LOADED_VERSIONS_KEY,
                loaded_versions.versions_of(listed_paths),
                sync_result_fields(synced_at, sync_status in SUCCESSFUL_SYNC_STATUSES, last_file_date=synced_at),
            )
            if sync_status not in SUCCESSFUL_SYNC_STATUSES:
                kbs_failed += 1

            processed_ds += 1

        except Exception as e:
            # don't let one KB kill the whole batch
            logger.error(
                f"Unhandled error for KB {getattr(kb, 'id', '<unknown>')}: {e}")
            errors.append(
                f"{getattr(kb, 'id', '<unknown>')} unhandled error: {str(e)}")
            kbs_failed += 1
            continue

    return {
        "status": "completed",
        "files_added": files_added_tot,
        "files_deleted": files_deleted_tot,
        "datasources_processed": processed_ds,
        "kbs_failed": kbs_failed,
        "errors": errors or None,
    }
