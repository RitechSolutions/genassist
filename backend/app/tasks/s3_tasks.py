import logging
import os
import tempfile
from datetime import datetime
from typing import Optional
from uuid import UUID

from celery import shared_task
from croniter import croniter

from app.core.observability.datadog_observability import datadog_observability
from app.core.utils.s3_utils import S3Client, S3KeysNotUsableError, s3_data_source_keys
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
from app.modules.data.s3_loaded_files import LOADED_FILES_KEY, document_id
from app.modules.data.scheduled_sync_files import (
    S3_LOADED_VERSIONS_KEY,
    SAVE_EVERY_LOADED_FILES,
    LoadedVersions,
    remove_emptied_file,
    save_loaded_versions,
    sync_result_fields,
)
from app.modules.data.utils import FileTextExtractor
from app.schemas.agent_knowledge import KBCreate
from app.services.agent_knowledge import KnowledgeBaseService
from app.services.datasources import DataSourceService
from app.tasks.base import run_async_in_celery

logger = logging.getLogger(__name__)


def _list_all_files(s3_client: S3Client, prefix: str) -> list:
    """Every file under the prefix, across all pages of the S3 listing."""
    files = []
    next_token = None
    while True:
        page_params = {"prefix": prefix}
        if next_token:
            page_params["continuation_token"] = next_token
        page = s3_client.list_files(**page_params)
        files.extend(page["files"])
        next_token = page.get("next_token")
        if not page.get("is_truncated") or not next_token:
            return files


def _s3_file_version(file_info: dict) -> Optional[str]:
    """What a listed file looked like; None when S3 gave no modified date."""
    last_modified = file_info.get("last_modified")
    if not last_modified:
        return None
    try:
        last_modified = datetime.strptime(last_modified, "%Y-%m-%dT%H:%M:%S%z").isoformat()
    except ValueError:
        pass
    return f"{last_modified}|{file_info.get('size')}|{file_info.get('etag')}"


def _versions_loaded_by_sync_now(extra_metadata: Optional[dict]) -> dict:
    """The versions Sync Now loaded, without the processing mode it adds at the end."""
    sync_now_versions = (extra_metadata or {}).get(LOADED_FILES_KEY) or {}
    return {key: version.rsplit("|", 1)[0] for key, version in sync_now_versions.items() if version}


@shared_task
def import_s3_files_to_kb():
    """
    Import files from S3 bucket into the knowledge base.

    Args:
        prefix: Filter files by prefix (folder path)
        file_extensions: List of file extensions to filter (e.g., ['.pdf', '.txt'])
        max_files: Maximum number of files to process
        embeddings_model: Model to use for embeddings
    """
    result = run_async_in_celery(
        import_s3_files_to_kb_async_with_scope(),
        timeout=45 * 60,
        task_name="import_s3_files_to_kb",
    )
    datadog_observability.tag_kb_sync("s3", result)
    return result


async def import_s3_files_to_kb_async_with_scope():
    """Wrapper to run S3 import for all tenants"""
    from app.tasks.base import run_task_with_tenant_support
    return await run_task_with_tenant_support(
        import_s3_files_to_kb_async,
        "S3 file import"
    )


async def import_s3_files_to_kb_async(kb_id: Optional[UUID] = None):
    """Async implementation of S3 file import"""
    logger.info("Starting S3 file import...")

    # AgentRAGService is now created on-demand per knowledge base
    kb_service = injector.get(KnowledgeBaseService)
    rag_manager = injector.get(AgentRAGServiceManager)

    if kb_id:
        kbList = [await kb_service.get_by_id(kb_id)]
    else:
        kbList = [kb for kb in await kb_service.get_all(sync_active=True) if kb.sync_source_id]

    processed_ds = 0
    kbs_failed = 0
    files_added_tot = 0
    files_deleted_tot = 0
    last_file_date = None
    kb_errors = []

    for kb in kbList:
        logger.debug(f"Processing knowledge base {kb.name}")


        ds = await injector.get(DataSourceService).get_by_id(kb.sync_source_id, True)
        if not ds:
            logger.debug(f"Knowledge base {kb.id} has no sync source")
            continue

        if ds.source_type.lower() != "s3":
            logger.debug(
                f"Knowledge base {kb.id} has a sync source that is not an S3 bucket ({ds.source_type})"
            )
            continue

        cron_string = kb.sync_schedule
        if not cron_string:
            logger.debug(f"Knowledge base {kb.id} has no sync schedule")
            continue

        cron_iter = croniter(cron_string)
        next_run_time = datetime.now()
        if kb.last_synced:
            logger.debug("Getting next run time from last synced")
            next_run_time = cron_iter.get_next(start_time=kb.last_synced)
            next_run_time = datetime.fromtimestamp(next_run_time)
            logger.debug(
                f"Knowledge base {kb.id} last synced at {kb.last_synced}, next run time: {next_run_time}"
            )

        if datetime.now() < next_run_time:
            logger.debug(
                f"Knowledge base {kb.id} is not due for sync, next sync at {next_run_time}"
            )
            continue

        if not ds.connection_data:
            logger.debug(
                f"Knowledge base {kb.id} has no connection data for sync source {ds.name}"
            )
            continue

        conn_data = ds.connection_data
        try:
            access_key, secret_key = s3_data_source_keys(conn_data)
        except S3KeysNotUsableError as refusal:
            logger.error(f"Knowledge base {kb.id} not synced: {refusal}")
            kb_errors.append(f"{kb.name}: {refusal}")
            kbs_failed += 1
            continue

        prefix = conn_data["prefix"]
        bucket = conn_data["bucket_name"]
        region = conn_data["region"]

        # Initialize S3 client
        s3_client = S3Client(
            bucket_name=bucket,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            region_name=region,
        )

        try:
            listed_files = _list_all_files(s3_client, prefix)
        except Exception as e:
            error_msg = f"{kb.name}: could not list the files in bucket {bucket}: {e}"
            logger.error(error_msg)
            kb_errors.append(error_msg)
            kbs_failed += 1
            continue

        if not listed_files:
            logger.debug(
                f"No files found in S3 with prefix: {prefix} in datasource {ds.name}"
            )
            processed_ds += 1
            kb.last_synced = kb.last_successful_sync = datetime.now()
            await kb_service.update(kb.id, KBCreate(**kb.__dict__))  # type: ignore
            continue

        files_added = 0
        files_deleted = 0
        errors_before = len(kb_errors)

        logger.debug("Getting existing files from RAG...")
        # Get existing documents using simplified manager
        existing_files = await rag_manager.get_document_ids(kb)
        logger.debug(
            f"Found {len(existing_files)} existing files in RAG for knowledge base {kb.id}"
        )
        logger.debug(f"Existing files: {existing_files}")

        loaded_versions = LoadedVersions(
            kb.extra_metadata,
            S3_LOADED_VERSIONS_KEY,
            existing_files,
            loaded_by_another_sync=_versions_loaded_by_sync_now(kb.extra_metadata),
        )
        listed_keys = [file_info["key"] for file_info in listed_files]
        listed_document_ids = {document_id(kb.id, key) for key in listed_keys}
        s3_new_files = [
            file_info
            for file_info in listed_files
            if loaded_versions.needs_loading(
                file_info["key"], document_id(kb.id, file_info["key"]), _s3_file_version(file_info)
            )
        ]
        logger.debug(
            f"Found {len(s3_new_files)} new or changed files in S3 to process for knowledge base {kb.id}"
        )
        logger.debug(f"New or changed files: {s3_new_files}")

        s3_deleted_files = [ex_file for ex_file in existing_files if ex_file not in listed_document_ids]
        logger.debug(
            f"Found {len(s3_deleted_files)} deleted files in S3 to process for knowledge base {kb.id}"
        )

        # Delete files from RAG
        if s3_deleted_files:
            for filename in s3_deleted_files:
                try:
                    logger.debug(f"Deleting file {filename} from RAG...")
                    await rag_manager.delete_document(kb, filename)
                    files_deleted += 1
                except Exception as e:
                    error_msg = f"Error deleting file {filename}: {str(e)}"
                    logger.error(error_msg)
                    kb_errors.append(error_msg)
                    continue

        current_file = 0
        # add new files to RAG
        for file_info in s3_new_files:
            if file_info.get("size", 0) == 0:
                logger.debug(f"Skipping empty object {file_info['key']}")
                loaded_versions.forget(file_info["key"])
                files_deleted += await remove_emptied_file(
                    rag_manager, kb, document_id(kb.id, file_info["key"]), existing_files, kb_errors
                )
                continue
            try:
                current_file += 1
                logger.debug(f"Processing file {current_file} of {len(s3_new_files)}")
                loaded_versions.forget(file_info["key"])

                # Download to disk and extract from path to avoid reading large objects into memory.
                tmp_path: str | None = None
                try:
                    suffix = os.path.splitext(file_info["key"])[1] or ".bin"
                    fd, tmp_path = tempfile.mkstemp(prefix="s3_", suffix=suffix)
                    os.close(fd)
                    ok = s3_client.download_file(file_info["key"], tmp_path)
                    if not ok:
                        raise Exception(f"Failed to download S3 object: {file_info['key']}")

                    logger.debug(f"Extracting text from {file_info}...")
                    extracted_text = FileTextExtractor().extract(path=tmp_path)
                finally:
                    if tmp_path and os.path.exists(tmp_path):
                        try:
                            os.unlink(tmp_path)
                        except OSError:
                            pass

                # Create knowledge base item
                last_file_date = datetime.strptime(
                    file_info["last_modified"], "%Y-%m-%dT%H:%M:%S%z"
                )
                if not kb.last_file_date or last_file_date > kb.last_file_date:
                    last_file_date = datetime.now()

                # add doc to RAG
                doc_id = "KB:" + str(kb.id) + "#" + file_info["key"]
                file_name = file_info["key"].split("/")[-1]

                metadata = {
                    "name": file_name,
                    "description": f"File in {kb.name} from S3 source {ds.name}",  # type: ignore
                    "kb_id": str(kb.id),
                }

                if not has_text(extracted_text):
                    files_deleted += await remove_emptied_file(rag_manager, kb, doc_id, existing_files, kb_errors)
                ensure_has_text(extracted_text, file_name)
                warning = await load_document(rag_manager, kb, doc_id, extracted_text, metadata, file_name)
                if warning:
                    kb_errors.append(warning)
                else:
                    loaded_versions.remember(file_info["key"], _s3_file_version(file_info))
                files_added += 1
                if files_added % SAVE_EVERY_LOADED_FILES == 0:
                    await save_loaded_versions(
                        kb_service, injector.get(TransactionManager), kb, S3_LOADED_VERSIONS_KEY,
                        loaded_versions.versions_of(listed_keys),
                    )

            except Exception as e:
                error_msg = f"Error processing file {file_info['key']}: {str(e)}"
                logger.error(error_msg)
                kb_errors.append(error_msg)
                continue

        # Update last synced time
        logger.debug(f"Updating knowledge base {kb.id} last synced time...")
        sync_status, _ = article_sync_outcome(
            sum(1 for file_info in s3_new_files if file_info.get("size", 0) != 0),
            files_added,
            kb_errors[errors_before:],
            had_articles=bool(existing_files),
        )
        await save_loaded_versions(
            kb_service, injector.get(TransactionManager), kb, S3_LOADED_VERSIONS_KEY,
            loaded_versions.versions_of(listed_keys),
            sync_result_fields(datetime.now(), sync_status in SUCCESSFUL_SYNC_STATUSES, last_file_date),
        )
        if sync_status not in SUCCESSFUL_SYNC_STATUSES:
            kbs_failed += 1

        files_added_tot += files_added
        files_deleted_tot += files_deleted
        processed_ds += 1

    res = {
        "status": "completed",
        "files_added": files_added_tot,
        "files_deleted": files_deleted_tot,
        "datasources_processed": processed_ds,
        "kbs_failed": kbs_failed,
        "errors": kb_errors if kb_errors else None,
    }

    logger.info("S3 file import completed")
    return res
