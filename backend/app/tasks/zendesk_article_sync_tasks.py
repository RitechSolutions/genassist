import logging
from datetime import datetime
from typing import Any, List, Optional
from uuid import UUID

from celery import shared_task
from croniter import croniter

from app.core.observability.datadog_observability import datadog_observability
from app.core.utils.html_utils import html2markdown, html2plaintext
from app.db.transaction_manager import TransactionManager
from app.dependencies.injector import injector
from app.modules.data.load_result import article_sync_outcome, load_document, sync_result_fields
from app.modules.data.manager import AgentRAGServiceManager
from app.modules.data.providers.models import DOCUMENT_TITLE_KEY
from app.modules.integration.zendesk import ZendeskConnector
from app.services.agent_knowledge import KnowledgeBaseService
from app.services.datasources import DataSourceService
from app.tasks.base import run_async_in_celery

logger = logging.getLogger(__name__)

ARTICLE_UPDATED_AT_KEY = "zendesk_article_updated_at"


async def _save_sync_result(
    kb_service: KnowledgeBaseService,
    started_kb: Any,
    fields: dict[str, Any],
    copy_dates: Optional[dict] = None,
) -> dict[str, Any]:
    """Write only the sync's own fields onto the current KB row and commit, so changes saved during the sync are kept."""
    from app.tasks.salesforce_article_sync_tasks import _current_kb_row

    row = await _current_kb_row(kb_service, started_kb.id)
    if row is None:
        logger.warning(f"Knowledge base {started_kb.id} was deleted during the sync; its result is not saved")
    else:
        fields = await _write_sync_fields(kb_service, row, started_kb, fields, copy_dates)
    await injector.get(TransactionManager).commit()
    return fields


async def _write_sync_fields(
    kb_service: KnowledgeBaseService,
    row: Any,
    started_kb: Any,
    fields: dict[str, Any],
    copy_dates: Optional[dict],
) -> dict[str, Any]:
    """Keep the copy dates only while the format and RAG settings are the ones the articles were copied with; otherwise clear them, so the next sync copies every article again."""
    from app.tasks.salesforce_article_sync_tasks import _settings_unchanged, _with_settings_warning

    if copy_dates is not None:
        settings_changed = not _settings_unchanged(row, started_kb)
        if settings_changed:
            copy_dates = {}
            fields = _with_settings_warning(fields)
        row.extra_metadata = {**(row.extra_metadata or {}), ARTICLE_UPDATED_AT_KEY: dict(copy_dates)}
    for name, value in fields.items():
        setattr(row, name, value)
    await kb_service.repository.update(row)
    return fields


def _parse_zendesk_category_ids(conn_data: dict[str, Any]) -> Optional[List[int]]:
    """Normalize category_id from connection data (legacy single value or list of IDs)."""
    raw = conn_data.get("category_id")
    if raw is None or raw == "" or raw == []:
        return None
    if isinstance(raw, (int, float)):
        return [int(raw)]
    if isinstance(raw, str):
        parts = [p.strip() for p in raw.split(",") if p.strip()]
        if not parts:
            return None
        return [int(p) for p in parts]
    if isinstance(raw, list):
        out: List[int] = []
        for item in raw:
            if item is None or item == "":
                continue
            if isinstance(item, (int, float)):
                out.append(int(item))
            else:
                s = str(item).strip()
                if s:
                    out.append(int(s))
        return out or None
    return None


def _is_visible_to_everyone(article: dict) -> bool:
    """True when the article has no user segment, so anyone can read it."""
    return article.get("user_segment_id") is None and not article.get("user_segment_ids")


def _is_copied(article: dict, include_unpublished: bool, include_restricted: bool) -> bool:
    """True when the KB settings let this article be copied."""
    allowed_by_publish_state = include_unpublished or article.get("draft") is False
    allowed_by_visibility = include_restricted or _is_visible_to_everyone(article)
    return allowed_by_publish_state and allowed_by_visibility


def _select_articles(articles: List[dict], include_unpublished: bool, include_restricted: bool) -> List[dict]:
    """Keep the articles the KB copies: published and visible to everyone unless included."""
    return [article for article in articles if _is_copied(article, include_unpublished, include_restricted)]


@shared_task
def import_zendesk_articles_to_kb(kb_id: Optional[str] = None, sync_now: bool = False):
    """
    Import articles from Zendesk Help Center into the knowledge base.
    When kb_id is provided, sync only that KB. Otherwise sync all KBs due for sync.
    sync_now: when True, bypass schedule and force immediate sync.
    """
    # 15min timeout. Beat fires every 15min with expires=900s, so a hung run
    # is force-cancelled (15min) before the next tick could enqueue a duplicate. This
    # bounds any single sync so a hung downstream call (RAG/embeddings/pgvector) cannot
    # wedge the solo-pool worker indefinitely, while still leaving generous headroom
    # for a large but healthy sync.
    result = run_async_in_celery(
        import_zendesk_articles_to_kb_async_with_scope(kb_id=kb_id, sync_now=sync_now),
        timeout=15 * 60,
        task_name="import_zendesk_articles_to_kb",
    )
    datadog_observability.tag_kb_sync("zendesk", result)
    return result


async def import_zendesk_articles_to_kb_async_with_scope(
    kb_id: Optional[str] = None, sync_now: bool = False
):
    """Wrapper to run Zendesk article import for all tenants"""
    from app.tasks.base import run_task_with_tenant_support
    result = await run_task_with_tenant_support(
        import_zendesk_articles_to_kb_async,
        "Zendesk article import",
        kb_id=UUID(kb_id) if kb_id else None,
        sync_now=sync_now,
    )
    if result.get("status") == "success":
        logger.debug(f"Results: {result.get('results')}")
    return result


async def import_zendesk_articles_to_kb_async(
    kb_id: Optional[UUID] = None, sync_now: bool = False
):
    """Async implementation of Zendesk article import.

    Persists ``last_synced``, ``last_sync_status``, and ``last_sync_error`` on the KB row
    so the UI can show outcome, and ``last_successful_sync`` when the sync succeeded.
    Returns aggregate counts plus ``per_kb`` for API responses.

    Note: ``KnowledgeBaseService.update`` uses ``exclude_none=True``; use ``last_sync_error=""``
    to clear a previous error on success.
    """
    logger.info("Starting Zendesk article import...")

    kb_service = injector.get(KnowledgeBaseService)
    rag_manager = injector.get(AgentRAGServiceManager)

    per_kb: List[dict[str, Any]] = []

    if not kb_id:
        kbList = await kb_service.get_all(kb_type="zendesk")
    else:
        from app.core.exceptions.exception_classes import AppException

        try:
            single = await kb_service.get_by_id(kb_id)
        except AppException:
            res = {
                "status": "failed",
                "error": f"Knowledge base {kb_id} not found",
                "articles_added": 0,
                "articles_deleted": 0,
                "articles_updated": 0,
                "datasources_processed": 0,
                "per_kb": [
                    {
                        "kb_id": str(kb_id),
                        "status": "failed",
                        "reason": "not_found",
                    }
                ],
            }
            logger.warning(res["error"])
            return res
        if single.type != "zendesk":
            res = {
                "status": "failed",
                "error": f"Knowledge base {kb_id} is not a Zendesk type (got {single.type!r})",
                "articles_added": 0,
                "articles_deleted": 0,
                "articles_updated": 0,
                "datasources_processed": 0,
                "per_kb": [
                    {
                        "kb_id": str(kb_id),
                        "name": single.name,
                        "status": "failed",
                        "reason": "wrong_kb_type",
                        "type": single.type,
                    }
                ],
            }
            logger.warning(res["error"])
            return res
        kbList = [single]

    if not kbList:
        return {
            "status": "completed",
            "message": "No Zendesk knowledge bases to process",
            "articles_added": 0,
            "articles_deleted": 0,
            "articles_updated": 0,
            "datasources_processed": 0,
            "per_kb": [],
        }

    processed_ds = 0
    kbs_failed = 0
    articles_added_tot = 0
    articles_deleted_tot = 0
    articles_updated_tot = 0
    last_file_date = None

    from app.tasks.salesforce_article_sync_tasks import _kb_as_it_is_now

    for listed_kb in kbList:
        kb = await _kb_as_it_is_now(kb_service, listed_kb.id)
        if kb is None:
            per_kb.append(
                {"kb_id": str(listed_kb.id), "name": listed_kb.name, "status": "skipped", "reason": "not_found"}
            )
            continue
        logger.debug(f"Processing knowledge base {kb.name}")

        if not sync_now and (kb.sync_active == 0 or not kb.sync_source_id):
            logger.debug(
                f"Knowledge base {kb.id} is not active or does not have a sync source"
            )
            per_kb.append(
                {
                    "kb_id": str(kb.id),
                    "name": kb.name,
                    "status": "skipped",
                    "reason": "sync_inactive_or_no_source",
                }
            )
            continue

        ds = await injector.get(DataSourceService).get_by_id(kb.sync_source_id, True)
        if not ds:
            logger.debug(f"Knowledge base {kb.id} has no sync source")
            per_kb.append(
                {
                    "kb_id": str(kb.id),
                    "name": kb.name,
                    "status": "skipped",
                    "reason": "datasource_not_found",
                }
            )
            continue

        if ds.source_type.lower() != "zendesk":
            logger.debug(
                f"Knowledge base {kb.id} has a sync source that is not Zendesk ({ds.source_type})"
            )
            if sync_now or kb_id is not None:
                await _save_sync_result(
                    kb_service, kb, sync_result_fields("error", f"Sync source is not Zendesk (type={ds.source_type})")
                )
                kbs_failed += 1
            per_kb.append(
                {
                    "kb_id": str(kb.id),
                    "name": kb.name,
                    "status": "skipped",
                    "reason": "datasource_not_zendesk",
                    "source_type": ds.source_type,
                }
            )
            continue

        # When sync_now or kb_id provided, bypass cron schedule check
        force_sync = sync_now or (kb_id is not None)
        cron_string = kb.sync_schedule
        if not cron_string and not force_sync:
            logger.debug(f"Knowledge base {kb.id} has no sync schedule")
            per_kb.append(
                {
                    "kb_id": str(kb.id),
                    "name": kb.name,
                    "status": "skipped",
                    "reason": "no_sync_schedule",
                }
            )
            continue
        if not force_sync:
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
                per_kb.append(
                    {
                        "kb_id": str(kb.id),
                        "name": kb.name,
                        "status": "skipped",
                        "reason": "not_due_per_schedule",
                        "next_sync_at": next_run_time.isoformat(),
                    }
                )
                continue

        if not ds.connection_data:
            logger.debug(
                f"Knowledge base {kb.id} has no connection data for sync source {ds.name}"
            )
            if sync_now or kb_id is not None:
                await _save_sync_result(
                    kb_service, kb, sync_result_fields("error", "Zendesk datasource has no connection data")
                )
                kbs_failed += 1
            per_kb.append(
                {
                    "kb_id": str(kb.id),
                    "name": kb.name,
                    "status": "skipped",
                    "reason": "no_connection_data",
                }
            )
            continue

        conn_data = ds.connection_data

        subdomain = conn_data.get("subdomain")
        # OAuth client-credentials fields (Zendesk removes API tokens on 2027-04-30).
        # conn_data is decrypted (get_by_id(..., True)), so client_secret is plaintext.
        locale = conn_data.get("locale")  # Optional
        category_ids = _parse_zendesk_category_ids(conn_data)
        section_id = conn_data.get("section_id")  # Optional

        # Build the connector up front so it is the single source of truth for the
        # resolved auth method, then validate the credentials that method needs.
        zendesk_connector = ZendeskConnector(
            subdomain=subdomain,
            email=conn_data.get("email"),
            api_token=conn_data.get("api_token"),
            auth_method=conn_data.get("auth_method"),
            client_id=conn_data.get("client_id"),
            client_secret=conn_data.get("client_secret"),
        )
        try:
            if not subdomain:
                raise ValueError("Zendesk subdomain is required")
            zendesk_connector._require_credentials()
            creds_ok, err = True, ""
        except ValueError as e:
            creds_ok, err = False, f"Incomplete Zendesk connection ({e})"

        if not creds_ok:
            logger.error(f"Knowledge base {kb.id}: {err}")
            await _save_sync_result(kb_service, kb, sync_result_fields("error", err))
            kbs_failed += 1
            per_kb.append(
                {
                    "kb_id": str(kb.id),
                    "name": kb.name,
                    "status": "error",
                    "reason": "incomplete_connection_data",
                }
            )
            continue

        try:
            fetched_articles = await zendesk_connector.fetch_articles(
                locale=locale,
                category_ids=category_ids,
                section_id=section_id,
            )

            allow_unpublished_articles = kb.extra_metadata.get("allow_unpublished_articles") or False
            include_restricted_articles = kb.extra_metadata.get("include_restricted_articles") or False
            content_format = kb.extra_metadata.get("content_format") or "text"

            # Parse article body in the configured content format
            def _parse_article_body(article: dict) -> str:
                body = article.get("body", "") or ""
                if not body:
                    return body
                if content_format == "html":
                    return body
                if content_format == "markdown":
                    base_url = article.get("html_url") or ""
                    return html2markdown(body, base_url)
                return html2plaintext(body)

            articles = _select_articles(fetched_articles, allow_unpublished_articles, include_restricted_articles)

            if not fetched_articles:
                logger.debug(
                    f"No articles found in Zendesk for datasource {ds.name}"
                )
                processed_ds += 1
                await _save_sync_result(kb_service, kb, sync_result_fields("success"))
                per_kb.append(
                    {
                        "kb_id": str(kb.id),
                        "name": kb.name,
                        "status": "success",
                        "articles_added": 0,
                        "articles_updated": 0,
                        "articles_deleted": 0,
                        "note": "no_articles_from_zendesk",
                    }
                )
                continue

            articles_added = 0
            articles_deleted = 0
            articles_updated = 0
            kb_errors = []

            logger.debug("Getting existing articles from RAG...")
            existing_articles = await rag_manager.get_document_ids(kb)
            logger.debug(
                f"Found {len(existing_articles)} existing articles in RAG for knowledge base {kb.id}"
            )

            # Create a set of article IDs from Zendesk
            zendesk_article_ids = {
                f"KB:{str(kb.id)}#article_{article['id']}" for article in articles
            }

            # Find new articles
            new_articles = [
                article
                for article in articles
                if f"KB:{str(kb.id)}#article_{article['id']}" not in existing_articles
            ]
            logger.debug(
                f"Found {len(new_articles)} new articles to process for knowledge base {kb.id}"
            )

            # Find deleted articles (exist in RAG but not in Zendesk)
            deleted_article_ids = [
                article_id
                for article_id in existing_articles
                if article_id.startswith(f"KB:{str(kb.id)}#article_")
                and article_id not in zendesk_article_ids
            ]
            logger.debug(
                f"Found {len(deleted_article_ids)} deleted articles to remove for knowledge base {kb.id}"
            )

            # Load last-known updated_at per article from KB extra_metadata (for skip-if-unchanged)
            article_updated_at_key = ARTICLE_UPDATED_AT_KEY
            stored_updated_at: dict = (kb.extra_metadata or {}).get(
                article_updated_at_key
            ) or {}
            # Work on a copy so we can persist it after add/update/delete
            article_updated_at_map = dict(stored_updated_at)

            def _is_article_edited(article: dict) -> bool:
                """True if we have no stored updated_at or Zendesk's is newer."""
                aid = str(article["id"])
                zendesk_updated = article.get("updated_at") or ""
                if not zendesk_updated:
                    return True  # unknown freshness, treat as edited to be safe
                stored = stored_updated_at.get(aid)
                if not stored:
                    return True  # first time we've seen it in stored state
                # ISO8601 strings compare correctly as strings
                return zendesk_updated > stored

            # Find updated articles (exist in both AND edited in Zendesk since last sync)
            updated_articles = []
            for article in articles:
                article_id = f"KB:{str(kb.id)}#article_{article['id']}"
                if article_id in existing_articles and _is_article_edited(article):
                    updated_articles.append(article)
            skipped_unchanged = sum(
                1
                for a in articles
                if f"KB:{str(kb.id)}#article_{a['id']}" in existing_articles
                and not _is_article_edited(a)
            )
            if skipped_unchanged:
                logger.debug(
                    f"Skipping {skipped_unchanged} existing articles (unchanged) for knowledge base {kb.id}"
                )

            # Delete removed articles from RAG and from our updated_at map
            article_id_prefix = f"KB:{str(kb.id)}#article_"
            if deleted_article_ids:
                for doc_id in deleted_article_ids:
                    try:
                        logger.debug(f"Deleting article {doc_id} from RAG...")
                        await rag_manager.delete_document(kb, doc_id)
                        articles_deleted += 1
                        if doc_id.startswith(article_id_prefix):
                            zendesk_id = doc_id[len(article_id_prefix) :]
                            article_updated_at_map.pop(zendesk_id, None)
                    except Exception as e:
                        error_msg = f"Error deleting article {doc_id}: {str(e)}"
                        logger.error(error_msg)
                        kb_errors.append(error_msg)
                        continue

            # Add new articles to RAG
            for article in new_articles:
                try:
                    article_id = f"KB:{str(kb.id)}#article_{article['id']}"
                    article_title = article.get("title", "Untitled Article")
                    article_url = article.get("html_url", "")
                    article_body = _parse_article_body(article)

                    content = f"{article_title}\n\n{article_body}"

                    metadata = {
                        "name": article_title,
                        DOCUMENT_TITLE_KEY: article_title,
                        "description": f"Zendesk article from {ds.name}",
                        "kb_id": str(kb.id),
                        "article_id": str(article["id"]),
                        "article_url": article_url,
                        "locale": article.get("locale", ""),
                        "section_id": str(article.get("section_id", "")),
                    }

                    warning = await load_document(rag_manager, kb, article_id, content, metadata, article_title)
                    if warning:
                        kb_errors.append(warning)
                    articles_added += 1
                    if article.get("updated_at"):
                        article_updated_at_map[str(article["id"])] = article[
                            "updated_at"
                        ]

                    # Track last file date
                    updated_at = article.get("updated_at")
                    if updated_at:
                        try:
                            article_date = datetime.fromisoformat(
                                updated_at.replace("Z", "+00:00")
                            )
                            if not last_file_date or article_date > last_file_date:
                                last_file_date = article_date
                        except Exception:
                            pass

                except Exception as e:
                    error_msg = f"Error processing article {article.get('id')}: {str(e)}"
                    logger.error(error_msg)
                    kb_errors.append(error_msg)
                    continue

            # Update existing articles
            for article in updated_articles:
                try:
                    article_id = f"KB:{str(kb.id)}#article_{article['id']}"
                    article_title = article.get("title", "Untitled Article")
                    article_url = article.get("html_url", "")
                    article_body = _parse_article_body(article)


                    content = f"{article_title}\n\n{article_body}"

                    metadata = {
                        "name": article_title,
                        DOCUMENT_TITLE_KEY: article_title,
                        "description": f"Zendesk article from {ds.name}",
                        "kb_id": str(kb.id),
                        "article_id": str(article["id"]),
                        "article_url": article_url,
                        "locale": article.get("locale", ""),
                        "section_id": str(article.get("section_id", "")),
                    }

                    # Loading replaces the stored version only once the new one is ready
                    warning = await load_document(rag_manager, kb, article_id, content, metadata, article_title)
                    if warning:
                        kb_errors.append(warning)
                    articles_updated += 1
                    if article.get("updated_at"):
                        article_updated_at_map[str(article["id"])] = article[
                            "updated_at"
                        ]

                    # Track last file date
                    updated_at = article.get("updated_at")
                    if updated_at:
                        try:
                            article_date = datetime.fromisoformat(
                                updated_at.replace("Z", "+00:00")
                            )
                            if not last_file_date or article_date > last_file_date:
                                last_file_date = article_date
                        except Exception:
                            pass

                except Exception as e:
                    error_msg = f"Error updating article {article.get('id')}: {str(e)}"
                    logger.error(error_msg)
                    kb_errors.append(error_msg)
                    continue

            # Update last synced time and persist article updated_at map (skip unchanged next run)
            logger.debug(f"Updating knowledge base {kb.id} last synced time...")
            sync_status, sync_message = article_sync_outcome(
                len(new_articles) + len(updated_articles),
                articles_added + articles_updated,
                kb_errors,
                had_articles=bool(existing_articles),
            )
            final_fields = sync_result_fields(sync_status, sync_message)
            if last_file_date:
                final_fields["last_file_date"] = last_file_date
            saved_fields = await _save_sync_result(
                kb_service, kb, final_fields, copy_dates=article_updated_at_map
            )
            if saved_fields["last_sync_status"] == "error":
                kbs_failed += 1

            articles_added_tot += articles_added
            articles_deleted_tot += articles_deleted
            articles_updated_tot += articles_updated
            processed_ds += 1
            entry: dict[str, Any] = {
                "kb_id": str(kb.id),
                "name": kb.name,
                "status": saved_fields["last_sync_status"],
                "articles_added": articles_added,
                "articles_updated": articles_updated,
                "articles_deleted": articles_deleted,
            }
            if kb_errors:
                entry["warnings"] = kb_errors[:10]
            per_kb.append(entry)

        except Exception as e:
            error_msg = f"Error processing Zendesk datasource {ds.name}: {str(e)}"
            logger.error(error_msg)
            await injector.get(TransactionManager).rollback()
            await _save_sync_result(kb_service, kb, sync_result_fields("error", str(e)))
            kbs_failed += 1
            per_kb.append(
                {
                    "kb_id": str(kb.id),
                    "name": kb.name,
                    "status": "error",
                    "error": str(e),
                }
            )
            continue

    res = {
        "status": "completed",
        "articles_added": articles_added_tot,
        "articles_deleted": articles_deleted_tot,
        "articles_updated": articles_updated_tot,
        "datasources_processed": processed_ds,
        "kbs_failed": kbs_failed,
        "per_kb": per_kb,
    }

    logger.info(
        "Zendesk article import completed: "
        f"{articles_added_tot} added, {articles_updated_tot} updated, "
        f"{articles_deleted_tot} deleted across {processed_ds} datasource(s)"
    )
    return res
