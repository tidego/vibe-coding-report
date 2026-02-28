"""Daily review orchestration service.

Coordinates the full review pipeline with two parallel workers:
  Worker A (Analyst): read conversations → chunk → LLM analyse → search → cross-cutting
  Worker B (SkillScout): agent-based skill exploration with terminal

Publishes merged Markdown report to Feishu and notifies the group chat.
"""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from config import (
    EXA_API_KEY,
    LLM_API_KEY,
    LLM_BASE_URL,
    REVIEW_CHUNK_CONCURRENCY,
    REVIEW_FULL_REANALYZE,
    REVIEW_LOOKBACK_DAYS,
    SKILL_SCOUT_ENABLED,
    SKILL_SCOUT_MAX_ROUNDS,
)
from services.conversation_reader import ConversationReader
from services.feishu_bot_service import FeishuBotService
from services.feishu_doc_service import FeishuDocService
from services.llm_service import ChunkReport, LLMService, ReviewReport
from services.review_state import ReviewState
from services.search_service import SearchService
from utils.cleanup import daily_cleanup
from utils.logger import get_logger

logger = get_logger(__name__)


@dataclass
class ReviewResult:
    """Outcome of a daily review run."""

    doc_url: str = ""
    summary: str = ""
    errors: list[str] = field(default_factory=list)
    conversation_count: int = 0


def _compute_chunk_id(entries: list) -> str:
    """Deterministic chunk ID from session IDs and timestamps."""
    raw = "|".join(
        f"{e.session_id}:{e.timestamp.isoformat()}" for e in entries
    )
    return hashlib.md5(raw.encode()).hexdigest()[:8]


class ReviewService:
    """Orchestrates the end-to-end daily review workflow."""

    def __init__(
        self,
        conversation_reader: ConversationReader | None = None,
        llm_service: LLMService | None = None,
        search_service: SearchService | None = None,
        doc_service: FeishuDocService | None = None,
        bot_service: FeishuBotService | None = None,
    ):
        self.reader = conversation_reader or ConversationReader()
        self.llm = llm_service or LLMService(api_key=LLM_API_KEY, base_url=LLM_BASE_URL)
        self.search = search_service or SearchService(api_key=EXA_API_KEY)
        self.doc_service = doc_service or FeishuDocService()
        self.bot_service = bot_service or FeishuBotService()

    async def run_daily_review(self, chat_id: str) -> ReviewResult:
        """Execute the complete daily review pipeline with parallel workers.

        Steps:
            0. Daily cleanup (clear chunk cache, rotate logs, reset state)
            1. Read today's conversations
            2. Chunk conversations using ConversationReader
            3. Worker A: Per-chunk LLM analysis → search → cross-cutting
            4. Worker B: SkillScout agent exploration (parallel with A)
            5. Merge results → Generate Markdown
            6. Create Feishu document
            7. Send notification to group
            8. Update state + clear chunk progress

        Args:
            chat_id: Feishu group chat ID to notify.

        Returns:
            ReviewResult with doc_url, summary, and any errors.
        """
        result = ReviewResult()
        now = datetime.now(timezone.utc)
        date_str = now.strftime("%Y-%m-%d")

        # 0. Daily cleanup ─────────────────────────────────────────
        daily_cleanup()

        state = ReviewState()

        # 1. Read conversations ------------------------------------------------
        try:
            if REVIEW_FULL_REANALYZE and not state.full_reanalyze_done:
                entries = self.reader.read_all_sessions(since=None)
                review_strategy = "full_reanalyze"
            else:
                lookback_since = now - timedelta(days=REVIEW_LOOKBACK_DAYS)
                last = state.last_reviewed_until
                since = max(lookback_since, last) if last else lookback_since
                entries = self.reader.read_all_sessions(since=since)
                review_strategy = "incremental"

            result.conversation_count = len(entries)
            logger.info(
                "review_read_conversations",
                count=len(entries),
                strategy=review_strategy,
            )
        except Exception as exc:
            msg = f"Failed to read conversations: {exc}"
            logger.error("review_read_error", error=str(exc))
            result.errors.append(msg)
            return result

        if not entries:
            result.summary = "无新对话记录，跳过复盘。"
            logger.info("review_skip_no_conversations")
            return result

        # 2. Chunk conversations -----------------------------------------------
        entry_chunks = self.reader.chunk_conversations(entries)
        logger.info("review_chunked", chunks=len(entry_chunks))

        # 3+4. Per-chunk: LLM analysis → search → enhance (concurrent) ---------
        already_processed = set(state.processed_chunks)
        sem = asyncio.Semaphore(REVIEW_CHUNK_CONCURRENCY)

        async def _process_chunk(idx: int, chunk_entries: list) -> ChunkReport | None:
            """Analyse one chunk, then search+enhance. Guarded by semaphore."""
            chunk_id = _compute_chunk_id(chunk_entries)

            # Resume: load previously processed chunk (no semaphore needed)
            if chunk_id in already_processed:
                saved = state.load_chunk_report(chunk_id)
                if saved:
                    logger.info("chunk_skipped_cached", chunk_id=chunk_id, idx=idx + 1)
                    return ChunkReport.from_dict(saved)

            async with sem:
                # -- LLM analysis --
                try:
                    logger.info("chunk_analyse_start", chunk_id=chunk_id, idx=idx + 1, total=len(entry_chunks))
                    report = await self.llm.review_chunk(chunk_entries, chunk_id=chunk_id)
                    if not report:
                        logger.warning("chunk_analyse_empty", chunk_id=chunk_id)
                        return None
                    state.mark_chunk_processed(chunk_id, report.to_dict())
                except Exception as exc:
                    msg = f"Chunk {idx + 1} LLM analysis failed: {exc}"
                    logger.error("chunk_analyse_error", chunk_id=chunk_id, error=str(exc))
                    result.errors.append(msg)
                    return None

                # -- Search + enhance --
                topics = report.topics[:3] if report.topics else []
                if topics:
                    try:
                        raw_results = await self.search.search_coding_tips(topics)
                        search_dicts = [
                            {
                                "title": r.title,
                                "url": r.url,
                                "snippet": r.snippet,
                                "published_date": r.published_date,
                            }
                            for r in raw_results
                        ]
                        if search_dicts:
                            await self.llm.enhance_chunk_with_search(report, search_dicts)
                        logger.info("chunk_search_done", chunk_id=report.chunk_id, resources=len(report.recommended_resources))
                    except Exception as exc:
                        msg = f"Chunk '{report.title}' search/enhance failed: {exc}"
                        logger.error("chunk_search_error", chunk_id=report.chunk_id, error=str(exc))
                        result.errors.append(msg)

                return report

        tasks = [_process_chunk(idx, entries) for idx, entries in enumerate(entry_chunks)]
        raw_reports = await asyncio.gather(*tasks)
        chunk_reports: list[ChunkReport] = [r for r in raw_reports if r is not None]

        logger.info(
            "review_chunks_done",
            analysed=len(chunk_reports),
            total=len(entry_chunks),
            concurrency=REVIEW_CHUNK_CONCURRENCY,
        )

        if not chunk_reports:
            result.summary = "LLM 未能生成有效报告。"
            return result

        # 5. Cross-cutting insights + Worker B (parallel) ----------------------
        # Collect topics from chunk reports for Worker B
        all_topics: list[str] = []
        for cr in chunk_reports:
            all_topics.extend(cr.topics[:2])
        all_topics = list(dict.fromkeys(all_topics))[:6]  # dedupe, max 6

        # Run cross-cutting (Worker A tail) and SkillScout (Worker B) in parallel
        async def _cross_cutting() -> list[str]:
            if len(chunk_reports) < 2:
                return []
            try:
                cc = await self.llm.generate_cross_cutting(chunk_reports)
                logger.info("review_cross_cutting_done", items=len(cc))
                return cc
            except Exception as exc:
                msg = f"Cross-cutting generation failed: {exc}"
                logger.error("review_cross_cutting_error", error=str(exc))
                result.errors.append(msg)
                return []

        async def _skill_scout():
            if not SKILL_SCOUT_ENABLED or not all_topics:
                return None
            try:
                from agents.skill_scout import SkillScout
                scout = SkillScout(llm=self.llm, max_rounds=SKILL_SCOUT_MAX_ROUNDS)
                report = await scout.run(all_topics)
                logger.info("skill_scout_done", skills=len(report.skills))
                return report
            except Exception as exc:
                msg = f"SkillScout failed: {exc}"
                logger.error("skill_scout_error", error=str(exc))
                result.errors.append(msg)
                return None

        cross_cutting, skill_report = await asyncio.gather(
            _cross_cutting(), _skill_scout()
        )

        # 6. Generate Markdown report ------------------------------------------
        try:
            markdown = await self.llm.generate_markdown_report(
                chunk_reports, cross_cutting, date_str,
                skill_report=skill_report,
            )
            logger.info("review_markdown_done", length=len(markdown))
        except Exception as exc:
            msg = f"Markdown generation failed: {exc}"
            logger.error("review_markdown_error", error=str(exc))
            result.errors.append(msg)
            summary = " | ".join(cr.title for cr in chunk_reports)
            markdown = f"# {date_str} Vibe Coding 提效建议\n\n{summary}"

        report = ReviewReport(chunk_reports=chunk_reports, cross_cutting=cross_cutting)
        result.summary = report.daily_summary

        # 7. Create Feishu document --------------------------------------------
        try:
            title = f"{date_str} Vibe Coding 提效建议"
            doc_id, doc_url = await self.doc_service.create_report_document(
                title=title, markdown_content=markdown
            )
            result.doc_url = doc_url
            logger.info("review_doc_created", doc_id=doc_id, doc_url=doc_url)
        except Exception as exc:
            msg = f"Feishu document creation failed: {exc}"
            logger.error("review_doc_error", error=str(exc))
            result.errors.append(msg)

        # 8. Notify group ------------------------------------------------------
        if result.doc_url:
            try:
                await self.bot_service.send_review_notification(
                    chat_id=chat_id,
                    doc_url=result.doc_url,
                    summary=result.summary[:500],
                )
                logger.info("review_notification_sent", chat_id=chat_id)
            except Exception as exc:
                msg = f"Notification failed: {exc}"
                logger.error("review_notify_error", error=str(exc))
                result.errors.append(msg)

        # 9. Update review state + clear chunk progress ------------------------
        state.mark_reviewed(until=now)
        if review_strategy == "full_reanalyze":
            state.mark_full_done()
        state.clear_chunk_progress()

        if result.errors:
            logger.warning("review_completed_with_errors", errors=result.errors)
        else:
            logger.info("review_completed_ok", doc_url=result.doc_url)

        return result

    async def close(self):
        """Shut down underlying HTTP clients."""
        await self.search.close()
        await self.bot_service.close()
