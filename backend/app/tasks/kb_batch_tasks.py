import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from io import BytesIO
from typing import Any, List, Optional, Tuple

from botocore.exceptions import ClientError
from celery import shared_task
from fastapi import UploadFile

from app.db.transaction_manager import TransactionManager
from app.dependencies.injector import injector
from app.modules.data.load_result import KnowledgeBaseUnavailableError, has_text, load_document
from app.modules.data.manager import AgentRAGServiceManager, save_load_action
from app.modules.data.s3_loaded_files import (
    LOADED_FILES_KEY,
    LoadedFiles,
    document_id,
    only_vector_store_enabled,
    replaced_document_id,
)
from app.modules.data.s3_sync_failures import (
    OutputFolderMoveError,
    failure_reason,
    failures_message,
)
from app.modules.data.scheduled_sync_files import S3_LOADED_VERSIONS_KEY, SHAREPOINT_LOADED_VERSIONS_KEY
from app.modules.data.utils.file_extractor import FileTextExtractor
from app.services.agent_knowledge import KnowledgeBaseService
from app.services.AzureStorageService import AzureStorageService
from app.services.datasources import DataSourceService
from app.services.llm_analysts import LlmAnalystService
from app.services.transcription import transcribe_audio_whisper
from app.tasks.base import run_async_in_celery
from app.tasks.salesforce_article_sync_tasks import _current_kb_row, import_salesforce_articles_to_kb_async
from app.tasks.zendesk_article_sync_tasks import import_zendesk_articles_to_kb_async

logger = logging.getLogger(__name__)

MOVED_FILE_TIMESTAMP_FORMAT = "%Y%m%d%H%M%S"
MOVED_FILE_NAME = re.compile(r"\d{14}_moved_[^/]+")

KNOWLEDGE_BASE_UNREACHABLE = (
    "The sync stopped because the knowledge base could not be reached. Files loaded before that are kept; try again later."
)


@shared_task
def batch_process_files_kb(kb_id: Optional[str] = None):
    """
    Celery task entry point.
    Runs async summary pipeline for Azure blob files.
    Accepts kb_id (single) - dispatches to appropriate Celery tasks by KB type.
    """
    return run_async_in_celery(
        batch_process_files_kb_async_with_scope(kb_id=kb_id),
        timeout=4 * 60,
        task_name="batch_process_files_kb",
    )


async def batch_process_files_kb_async_with_scope(
    kb_id: Optional[str] = None,
):
    """
    Wrapper to run KB batch processing.

    Args:
        kb_id: Specific KB ID to process.
    """
    from app.tasks.base import run_task_with_tenant_support

    return await run_task_with_tenant_support(
        batch_process_files_kb_async,
        "KB batch processing",
        kb_id=kb_id
    )


async def batch_process_files_kb_async(
    kb_id: Optional[str] = None
):
    dsService = injector.get(DataSourceService)
    llmService = injector.get(LlmAnalystService)
    kbService = injector.get(KnowledgeBaseService)
    agentRAGServiceManager = injector.get(AgentRAGServiceManager)

    # Resolve list of kb_ids to process
    ids_to_process: List[str] = [kb_id] if kb_id else []

    # Dispatch KBs by type: Zendesk runs inline in this async context so the caller
    # (API or Celery worker) gets results and we respect the current tenant context.
    # Queuing import_zendesk_articles_to_kb.delay() here duplicated work and ran
    # run_task_with_tenant_support in the worker (master + all tenants) for one KB.
    zendesk_sync_results: list = []
    salesforce_sync_results: list = []
    # KBs that could not be synced at all; the manual sync reports them as a failure.
    kbs_not_synced: list = []
    kb_items = []
    for kid in ids_to_process:
        try:
            kb_item = await kbService.get_by_id(kid)

            # used for sync now on Zendesk KBs
            if kb_item.type.lower() == "zendesk":
                logger.debug(f"Running Zendesk article import inline for KB {kb_item.id}")
                zres = await import_zendesk_articles_to_kb_async(
                    kb_id=kb_item.id, sync_now=True
                )
                zendesk_sync_results.append(
                    {"kb_id": str(kb_item.id), "type": "zendesk", "result": zres}
                )
            elif kb_item.type.lower() == "salesforce":
                logger.debug(f"Running SalesForce article import inline for KB {kb_item.id}")
                sres = await import_salesforce_articles_to_kb_async(
                    kb_id=kb_item.id, sync_now=True
                )
                salesforce_sync_results.append(
                    {"kb_id": str(kb_item.id), "type": "salesforce", "result": sres}
                )
            else:
                # Queue regular KB batch processing task
                kb_items.append(kb_item)
        except Exception as e:
            logger.warning(f"Could not fetch KB {kid}: {e}")
            kbs_not_synced.append(str(kid))
            continue

    # Inline processing for non-zendesk types (s3, azure_blob, etc.)
    count_kbs = len(kb_items)
    count_success = 0
    count_skipped = 0
    count_fail = 0
    count_unchanged = 0
    s3_files_tried = 0
    s3_files_failed: List[Tuple[str, str]] = []
    kb_error_message: Optional[str] = None
    files_processed = []
    count_zendesk_syncs = len(zendesk_sync_results)

    # Process KBs
    for kb_item in kb_items:
        if kb_item.type not in ["s3", "sharepoint", "smb_share_folder", "azure_blob", "google_bucket"]:
            # Only process KBs with folder structured sources for this task
            count_skipped += 1
            continue

        # KB/Datasourcce type is supported
        # Get KB Paramters/RAG configuration/Schedule details
        synch_schedule = kb_item.sync_schedule
        enable_synch = True if kb_item.sync_schedule else False
        save_output = kb_item.extra_metadata.get("save_output", False)
        llm_analyst_id = kb_item.extra_metadata.get("llm_analyst_id", None)
        # "none", "extract" or "transcribe"; the form saves "None" as empty
        processing_mode = kb_item.extra_metadata.get("processing_mode") or "none"
        save_output_path = kb_item.extra_metadata.get("save_output_path", "output/")
        processing_filter = kb_item.extra_metadata.get("processing_filter", "*.*")
        save_in_conversation = kb_item.extra_metadata.get("save_in_conversation", False)
        transcription_engine = kb_item.extra_metadata.get("transcription_engine", "openai_whisper") # "google_chirp3", "openai_whisper"

        vector_config = kb_item.rag_config.get("vector", {})
        vector_enabled = vector_config.get("enabled", False)
        chunk_size = vector_config.get("chunk_size", 1000)
        chunk_overlap = vector_config.get("chunk_overlap", 200)
        chunk_strategy = vector_config.get("chunk_strategy", "recursive") # "recursive", "semantic", "simple"
        embedding_type = vector_config.get("embedding_type", "huggingface")
        vector_db_host = vector_config.get("vector_db_host", "localhost")
        vector_db_port = vector_config.get("vector_db_port", 8005)
        vector_db_type = vector_config.get("vector_db_type", "pgvector") # "pgvector", "chroma", "qdrant"
        chunk_separators = vector_config.get("chunk_separators", "\\n\\n,\\n, ,") # for recursive chunking
        embedding_model_id = vector_config.get("embedding_model_id", "all-MiniLM-L6-v2") # for cloud embedding services like AWS, Azure, etc.
        embedding_model_name = vector_config.get("embedding_model_name", "all-MiniLM-L6-v2") # for local embedding models
        chunk_keep_separator = vector_config.get("chunk_keep_separator", True)
        chunk_strip_whitespace = vector_config.get("chunk_strip_whitespace", True)
        vector_db_collection_name = vector_config.get("vector_db_collection_name", "default")
        embedding_normalize_embeddings = vector_config.get("embedding_normalize_embeddings", True)


        # Get datasource details
        ds_item = await dsService.get_by_id(kb_item.sync_source_id, True)

        # If datasource is missing or invalid, log and skip
        if not ds_item:
            logger.error(f"KB {kb_item.id} has no valid datasource with id {kb_item.sync_source_id}. Failling.")
            count_fail += 1
            kbs_not_synced.append(str(kb_item.id))
            continue


        conn = ds_item.connection_data
        logger.debug(f"Processing {ds_item.source_type} Datasource: {ds_item.name} for KB: {kb_item.name}")

        keyid_username=""
        secret_password=""
        bucket_server=""
        prefix_input_folder=""
        filter_pattern= ""
        region=""



        ##############################################
        # Process S3 Datasource/KB
        if ds_item.source_type.lower() == "s3":
            try:
                keyid_username, secret_password = s3_data_source_keys(conn)
            except S3KeysNotUsableError as refusal:
                logger.error(f"KB {kb_item.id} not synced: {refusal}")
                count_fail += 1
                kb_error_message = str(refusal)
                continue
            bucket_server = conn.get("bucket_name")
            prefix_input_folder = (conn.get("prefix") or "").lstrip("/").strip()
            filter_pattern = processing_filter # filter defined in KB not DS
            region = conn.get("region", "us-east-1")

            try:
                s3_files = await s3_list_source(
                    api_key = keyid_username,
                    api_secret = secret_password,
                    region = region,
                    bucket_name = bucket_server,
                    prefix = prefix_input_folder,
                    filter = filter_pattern
                )
            except Exception as e:
                logger.error(f"KB {kb_item.id} not synced: could not list bucket {bucket_server}: {e}")
                count_fail += 1
                kb_error_message = f"Could not read the files in bucket {bucket_server}: {failure_reason(e)}."
                continue

            s3_access = {
                "api_key": keyid_username,
                "api_secret": secret_password,
                "region": region,
                "bucket_name": bucket_server,
            }
            listed_files = s3_files.get("files", [])
            listed_document_ids = {document_id(kb_item.id, s3_file["key"]) for s3_file in listed_files}
            files_stay_in_folder = not save_output_path
            skips_unchanged_files = files_stay_in_folder and only_vector_store_enabled(kb_item.rag_config)
            stored_document_ids = await agentRAGServiceManager.get_document_ids(kb_item) if skips_unchanged_files else []
            loaded_files = LoadedFiles(
                kb_item.id, stored_document_ids, kb_item.extra_metadata.get(LOADED_FILES_KEY), processing_mode
            )
            datasource_name = ds_item.name
            run = _S3SyncRun(
                rag_manager=agentRAGServiceManager,
                kb_item=kb_item,
                ds_item=ds_item,
                s3_access=s3_access,
                processing_mode=processing_mode,
                vector_enabled=vector_enabled,
                save_output_path=save_output_path,
                loaded_files=loaded_files,
                listed_document_ids=listed_document_ids,
            )
            try:
                for s3_file in listed_files:
                    file_key = s3_file["key"]
                    if s3_file.get("size", 0) == 0:
                        logger.debug(f"Skipping empty file: {file_key}")
                        count_skipped += 1
                        continue
                    if _is_moved_output_file(file_key, save_output_path):
                        logger.debug(f"Skipping {file_key}: an earlier sync moved it to the output folder")
                        count_skipped += 1
                        continue
                    if skips_unchanged_files and loaded_files.is_current(s3_file):
                        logger.debug(f"Skipping unchanged file: {file_key}")
                        count_unchanged += 1
                        continue
                    s3_files_tried += 1
                    try:
                        had_text_to_load = await _sync_s3_file(run, s3_file)
                    except KnowledgeBaseUnavailableError as e:
                        logger.error(f"KB {kb_item.id} sync stopped at {file_key}: {e}")
                        count_fail += 1
                        kb_error_message = KNOWLEDGE_BASE_UNREACHABLE
                        break
                    except Exception as e:
                        reason = failure_reason(e)
                        logger.error(f"{file_key} not synced: {reason}; error: {e!r}")
                        s3_files_failed.append((file_key, reason))
                        count_fail += 1
                        continue
                    if had_text_to_load:
                        count_success += 1
                    else:
                        logger.warning(f"{file_key} has no readable text; it was not loaded into the knowledge base")
                        count_skipped += 1
            finally:
                if skips_unchanged_files:
                    await _save_loaded_files(kbService, kb_item, loaded_files.versions_of(listed_files))

            logger.info(f"Finished processing S3 datasource {datasource_name} for KB {kb_item.name}\n - {count_success} files processed, \n - {count_unchanged} files unchanged, \n - {count_skipped} files skipped, and \n - {count_fail} failures.")



        elif ds_item.source_type.lower() == "azure_blob":
            # # Required connection details stored in datasource connection_data
            container = conn.get("container_name")
            prefix = conn.get("input_prefix", "incoming")
            summary_prefix = conn.get("summary_prefix", "summary")

            azure = AzureStorageService(
                connection_string=conn.get("connection_string"),
                container_name=container
            )

            # List files to summarize
            files = azure.file_list(prefix=prefix)
            if not files:
                logger.debug(f"No files found in container: {container}/{prefix}")
                continue

            for blob_path in files:
                filename = blob_path.replace(prefix + "/", "")  # Clean file name

                try:
                    logger.debug(f"Reading blob: {blob_path}")
                    container_client = azure._get_container()
                    blob_client = container_client.get_blob_client(blob_path)

                    content_bytes = blob_client.download_blob().readall()
                    content = content_bytes.decode("utf-8", errors="ignore")

                    # Generate Summary via LLM
                    logger.debug(f"Summarizing {filename}...")
                    summary_text = await llmService.generate_summary(content)

                    # Save summary file in summary folder
                    summary_filename = f"{filename}.summary.txt"
                    azure.file_upload_content(
                        local_file_content=summary_text.encode("utf-8"),
                        local_file_name=summary_filename,
                        destination_name=summary_filename,
                        prefix=summary_prefix
                    )

                    files_processed.append({"file": filename, "summary": summary_filename})
                    count_success += 1

                except Exception as e:
                    count_fail += 1
                    logger.error(f"Failed to summarize {filename}: {str(e)}")

    result = {
        "total_kbs": count_kbs,
        "processed_kbs": count_success,
        "failed_kb": count_fail,
        "skipped_kbs": count_skipped,
        "files": files_processed,
        "zendesk_sync_results": zendesk_sync_results,
        "zendesk_kbs_synced": count_zendesk_syncs,
        "salesforce_sync_results": salesforce_sync_results,
        "salesforce_kbs_synced": len(salesforce_sync_results),
        "kbs_not_synced": kbs_not_synced,
    }
    if s3_files_failed:
        result["status"] = "error"
        result["message"] = failures_message(s3_files_failed, s3_files_tried)
    if kb_error_message:
        result["status"] = "error"
        result["message"] = kb_error_message

    return result




############################################
#  S3 Helper  FUnctions (to be moved to a separate module)
############################################
import fnmatch

from app.core.utils.s3_utils import S3KeysNotUsableError, build_s3_client, s3_data_source_keys


@dataclass
class _S3SyncRun:
    """What every file of one S3 Sync Now needs."""

    rag_manager: AgentRAGServiceManager
    kb_item: Any
    ds_item: Any
    s3_access: dict
    processing_mode: str
    vector_enabled: bool
    save_output_path: Optional[str]
    loaded_files: LoadedFiles
    listed_document_ids: set


async def _sync_s3_file(run: _S3SyncRun, s3_file: dict) -> bool:
    """Load one listed file and move it to the output folder; False when it had no text to load."""
    file_key = s3_file["key"]
    file_content = await s3_download_file(**run.s3_access, item=file_key)
    logger.debug(f"Downloaded file {file_key} with size {s3_file['size']} bytes")
    extracted_content = await get_content_from_file(mode=run.processing_mode, file=file_content)
    has_readable_text = has_text(extracted_content.get("content"))
    loads_into_knowledge_base = run.vector_enabled and has_readable_text
    if loads_into_knowledge_base:
        await _load_s3_file(run, s3_file, extracted_content)
    if run.save_output_path:
        await _move_synced_file(run, file_key, loads_into_knowledge_base)
    had_nothing_to_load = run.vector_enabled and not has_readable_text
    return not had_nothing_to_load


async def _load_s3_file(run: _S3SyncRun, s3_file: dict, extracted_content: dict) -> None:
    """Store the file's text under its full path, replacing the document an earlier sync stored under its name."""
    run.loaded_files.forget(s3_file)
    await _remove_file_name_document(run.rag_manager, run.kb_item, s3_file["key"], run.listed_document_ids)
    await _add_s3_document(run.rag_manager, run.kb_item, run.ds_item, s3_file["key"], extracted_content)
    run.loaded_files.remember(s3_file)


async def _move_synced_file(run: _S3SyncRun, file_key: str, was_loaded: bool) -> None:
    """Move the file to the output folder; a failed move names what was already done."""
    try:
        await _move_to_output_folder(run.s3_access, file_key, run.save_output_path)
    except Exception as e:
        already_done = "loaded into the knowledge base, but " if was_loaded else ""
        raise OutputFolderMoveError(f"{already_done}not moved to the output folder: {failure_reason(e)}") from e


async def _add_s3_document(
    rag_manager: AgentRAGServiceManager, kb_item, ds_item, file_key: str, extracted_content: dict
) -> None:
    """Add the extracted text to the knowledge base; raises when no store took it."""
    file_name = extracted_content.get("file_name", "unknown_file")
    rag_doc_id = document_id(kb_item.id, file_key)
    rag_doc_metadata = extracted_content.get("metadata", {})
    rag_doc_metadata["name"] = file_name
    rag_doc_metadata["description"] = f"File in {kb_item.name} from S3 source {ds_item.name}"
    rag_doc_metadata["kb_id"] = str(kb_item.id)
    logger.debug(f"Adding document {rag_doc_id} to RAG service for KB {kb_item.id}\nMetadata: {rag_doc_metadata}")

    warning = await load_document(
        rag_manager, kb_item, rag_doc_id, extracted_content["content"], rag_doc_metadata, file_name, legra_finalize=True
    )
    if warning:
        logger.warning(warning)


async def _remove_file_name_document(
    rag_manager: AgentRAGServiceManager, kb_item, file_key: str, listed_document_ids: set
) -> None:
    """Remove the document an earlier sync stored for this file under its name alone."""
    old_document_id = replaced_document_id(kb_item.id, file_key, listed_document_ids)
    if old_document_id:
        logger.debug(f"Removing {old_document_id}, replaced by {document_id(kb_item.id, file_key)}")
        await rag_manager.delete_document(kb_item, old_document_id)


async def _save_loaded_files(kb_service: KnowledgeBaseService, started_kb, versions: dict) -> None:
    """Write only the loaded-file versions onto the current KB row; when that fails the files are loaded again next time."""
    transactions = injector.get(TransactionManager)
    try:
        row = await _current_kb_row(kb_service, started_kb.id)
        if row is not None:
            await _write_loaded_files(kb_service, row, started_kb, versions)
        await transactions.commit()
    except Exception as e:
        logger.warning(f"Could not save the loaded files of KB {started_kb.id}: {e}")
        await transactions.rollback()


async def _write_loaded_files(kb_service: KnowledgeBaseService, row, started_kb, versions: dict) -> None:
    """Keep no versions when a save during the sync made the documents outdated, so the next sync loads every file."""
    documents_outdated = save_load_action(started_kb, row) == "clear"
    versions_to_keep = {} if documents_outdated else versions
    stored_versions = (row.extra_metadata or {}).get(LOADED_FILES_KEY) or {}
    if versions_to_keep == stored_versions:
        return
    row.extra_metadata = {**(row.extra_metadata or {}), LOADED_FILES_KEY: versions_to_keep}
    await kb_service.repository.update(row)


LOADED_FILE_RECORD_KEYS = {
    "s3": (LOADED_FILES_KEY, S3_LOADED_VERSIONS_KEY),
    "sharepoint": (SHAREPOINT_LOADED_VERSIONS_KEY,),
}


async def keep_loaded_files_on_save(kb_service: KnowledgeBaseService, kb_id, incoming) -> None:
    """On save, keep the loaded-file records the KB row holds, or none when the save clears the documents."""
    record_keys = LOADED_FILE_RECORD_KEYS.get(incoming.type)
    if not record_keys:
        return
    current_row = await _current_kb_row(kb_service, kb_id)
    if current_row is None:
        return
    documents_cleared = save_load_action(current_row, incoming) == "clear"
    incoming.extra_metadata = _metadata_with_stored_records(
        incoming.extra_metadata, current_row.extra_metadata, record_keys, documents_cleared
    )


def _metadata_with_stored_records(incoming_metadata, stored_metadata, record_keys, documents_cleared: bool) -> dict:
    """The incoming metadata with each record taken from the row, since the form may hold an older copy."""
    metadata = dict(incoming_metadata or {})
    stored = stored_metadata or {}
    for key in record_keys:
        if documents_cleared:
            metadata[key] = {}
        elif stored.get(key) is None:
            metadata.pop(key, None)
        else:
            metadata[key] = stored[key]
    return metadata


def _output_folder(output_path: str) -> str:
    return output_path.rstrip("/") + "/"


def _moved_file_name(file_key: str, moved_at: datetime) -> str:
    return f"{moved_at.strftime(MOVED_FILE_TIMESTAMP_FORMAT)}_moved_{file_key.split('/')[-1]}"


async def _move_to_output_folder(s3_access: dict, file_key: str, output_path: str) -> None:
    """Move a processed input file to the output folder under a timestamped name."""
    destination_key = _output_folder(output_path) + _moved_file_name(file_key, datetime.now())
    await s3_move_file(**s3_access, item=file_key, destination=destination_key)


def _is_moved_output_file(file_key: str, output_path: Optional[str]) -> bool:
    """Whether a listed file is a copy an earlier sync moved, so it is not loaded again."""
    if not output_path:
        return False
    folder = _output_folder(output_path)
    if not file_key.startswith(folder):
        return False
    return MOVED_FILE_NAME.fullmatch(file_key[len(folder):]) is not None


async def s3_list_source(
    api_key: str,
    api_secret: str,
    region: str,
    bucket_name: str,
    prefix: str = None,
    filter: str = None
):

    """Every file under the prefix that matches the filter, across all pages of the listing."""
    s3_client = build_s3_client(aws_access_key_id=api_key, aws_secret_access_key=api_secret, region_name=region)
    list_params = {"Bucket": bucket_name}
    cleaned_prefix = (prefix or "").lstrip("/").strip()
    if cleaned_prefix:
        list_params["Prefix"] = cleaned_prefix

    files = []
    for page in s3_client.get_paginator("list_objects_v2").paginate(**list_params):
        for obj in page.get("Contents", []):
            key = obj["Key"]
            if filter and not fnmatch.fnmatch(key, filter):
                continue
            files.append({
                "key": key,
                "size": obj["Size"],
                "last_modified": obj["LastModified"],
                "etag": obj.get("ETag"),
            })
    return {"files": files}

#################################

async def s3_download_file(
    api_key: str,
    api_secret: str,
    region: str,
    bucket_name: str,
    item: str
):

    try:
        s3_client = build_s3_client(aws_access_key_id=api_key, aws_secret_access_key=api_secret, region_name=region)

        # Get object metadata
        metadata = s3_client.head_object(
            Bucket=bucket_name,
            Key=item
        )

        file_size = metadata["ContentLength"]
        last_modified = metadata["LastModified"]
        # Create in-memory file object
        file_object = BytesIO()

        s3_client.download_fileobj(
            Bucket=bucket_name,
            Key=item,
            Fileobj=file_object
        )

        # Move pointer to beginning like a real file
        file_object.seek(0)

        file_object.name = item.split("/")[-1]
        file_object.filename = file_object.name # for compatibility with FileTextExtractor and other file processing functions that expect a filename attribute
        file_object.length = file_size
        file_object.last_modified = last_modified

        return file_object

    except ClientError as e:
        raise Exception(f"S3 download failed: {str(e)}") from e

#####################
async def s3_move_file(
    api_key: str,
    api_secret: str,
    region: str,
    bucket_name: str,
    item: str,
    destination: str
):
    try:
        s3_client = build_s3_client(aws_access_key_id=api_key, aws_secret_access_key=api_secret, region_name=region)
        s3_client.copy_object(
            Bucket=bucket_name,
            CopySource={'Bucket': bucket_name, 'Key': item},
            Key=destination
        )
        logger.debug(f"Copied processed file {item} to {destination}")

        # Delete original file after copying (MOVE Logic)
        try:
            s3_client.delete_object(Bucket=bucket_name, Key=item)
        except ClientError:
            _remove_copy(s3_client, bucket_name, destination)
            raise
        logger.debug(f"Deleted original file {item} after processing")
    except ClientError as e:
        raise Exception(f"S3 move failed: {str(e)}") from e


def _remove_copy(s3_client, bucket_name: str, destination: str) -> None:
    """Undo the copy of a file that stays in the input folder, so the next sync does not copy it twice."""
    try:
        s3_client.delete_object(Bucket=bucket_name, Key=destination)
    except ClientError as e:
        logger.warning(f"Could not remove the copy {destination}: {e}")

############################################
#  Helper that returns content from the file based on processing mode (none, extract, transcribe, etc.)
############################################

async def get_content_from_file(mode: str, file):
    """
    Reads or processes file content depending on mode.

    mode:
        - 'none'       -> treat as plain text file
        - 'transcribe' -> use whisper to transcribe file (only audio files)
        - 'extract'    -> use FileTextExtractor().extract() to extract text from file (for pdf, docx, etc.)

    Returns:
        str
    """

    try:
        if not file:
            raise ValueError("File is required")

        result = {
                "file_name": file.name,
                "file_size": file.length,
                "last_modified": file.last_modified.astimezone(timezone.utc).isoformat() if file.last_modified else None,
                "content": None,
                "metadata" :{
                    "file_name": file.filename,
                    "file_size": file.length,
                    "last_modified": file.last_modified.astimezone(timezone.utc).isoformat() if file.last_modified else None,
                    "extracttion_mode": mode,
                }
        }
        # Ensure file pointer is at beginning
        if hasattr(file, "seek"):
            file.seek(0)


        # MODE: NONE (plain text)
        if mode == "none":
            content = file.read()

            # If bytes, decode
            if isinstance(content, bytes):
                result["content"] = content.decode("utf-8", errors="ignore")
            else:
                result["content"] = content

            return result


        elif mode == "transcribe":
            the_file = UploadFile(
                filename=file.filename,
                file=file,
                size=file.length,
                headers={"content-type": "application/octet-stream"}
            )
            transcribed_recording = await transcribe_audio_whisper(the_file)

            result["content"] = transcribed_recording.get("text", "")
            result["file_name"] = file.filename
            result["file_size"] = file.length
            result["last_modified"] = file.last_modified.astimezone(timezone.utc).isoformat() if file.last_modified else None
            result["metadata"] = {
                "file_name": file.filename,
                "file_size": file.length,
                "last_modified": file.last_modified.astimezone(timezone.utc).isoformat() if file.last_modified else None,
                "audio_duration": transcribed_recording.get("audio_duration", None),
                "processing_time": transcribed_recording.get("processing_time", None),
                "model_name": transcribed_recording.get("model_name", None),
                "device": transcribed_recording.get("device", None)
            }


            return result


        elif mode == "extract":

            result["content"] = FileTextExtractor().extract(filename=file.filename, content=file.read())

            return result

        else:
            raise ValueError(f"Unsupported mode: {mode}")

    except Exception as e:
        raise Exception(f"Failed to process file in mode '{mode}': {str(e)}") from e

