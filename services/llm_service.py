"""LLM service for conversation review and summarization."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Optional

from openai import AsyncOpenAI, APITimeoutError, RateLimitError

from config import AI_REPLY_MAX_CHARS, LLM_MAX_CONTEXT_TOKENS
from services.prompts import REVIEW_CHUNK_PROMPT, ENHANCE_SEARCH_PROMPT, CROSS_CUTTING_PROMPT
from utils.logger import get_logger
from utils.retry import async_retry

logger = get_logger(__name__)

# ── Dynamic chunk sizing based on configured context window ──

_CHARS_PER_TOKEN = 2  # conservative estimate
_SYSTEM_PROMPT_CHARS = 2000  # headroom for system prompt


def _get_chunk_char_limit() -> int:
    return LLM_MAX_CONTEXT_TOKENS * _CHARS_PER_TOKEN - _SYSTEM_PROMPT_CHARS


@dataclass
class ChunkReport:
    chunk_id: str = ""
    title: str = ""
    summary: str = ""
    prompt_suggestions: list[str] = field(default_factory=list)
    workflow_improvements: list[str] = field(default_factory=list)
    code_observations: list[str] = field(default_factory=list)
    recommended_resources: list[dict] = field(default_factory=list)
    topics: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "chunk_id": self.chunk_id,
            "title": self.title,
            "summary": self.summary,
            "prompt_suggestions": self.prompt_suggestions,
            "workflow_improvements": self.workflow_improvements,
            "code_observations": self.code_observations,
            "recommended_resources": self.recommended_resources,
            "topics": self.topics,
        }

    @staticmethod
    def from_dict(d: dict) -> ChunkReport:
        return ChunkReport(
            chunk_id=d.get("chunk_id", ""),
            title=d.get("title", d.get("chunk_title", "")),
            summary=d.get("summary", d.get("daily_summary", "")),
            prompt_suggestions=d.get("prompt_suggestions", []),
            workflow_improvements=d.get("workflow_improvements", []),
            code_observations=d.get("code_observations", []),
            recommended_resources=d.get("recommended_resources", []),
            topics=d.get("topics", []),
        )


@dataclass
class ReviewReport:
    """Aggregation container for backward compatibility."""

    chunk_reports: list[ChunkReport] = field(default_factory=list)
    cross_cutting: list[str] = field(default_factory=list)

    @property
    def daily_summary(self) -> str:
        return " | ".join(cr.title for cr in self.chunk_reports if cr.title)

    @property
    def recommended_resources(self) -> list[dict]:
        return [r for cr in self.chunk_reports for r in cr.recommended_resources]


class LLMService:
    """Talks to an OpenAI-compatible LLM endpoint for review generation."""

    def __init__(self, api_key: str, base_url: str, model: str = ""):
        # Ensure base_url ends with /v1 for OpenAI-compatible APIs
        if base_url and not base_url.rstrip('/').endswith('/v1'):
            base_url = base_url.rstrip('/') + '/v1'
        self.client = AsyncOpenAI(api_key=api_key, base_url=base_url)
        self.model = model or os.getenv("LLM_MODEL", "gpt-5.3-codex")

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @async_retry(
        max_retries=3,
        base_delay=2.0,
        retryable_exceptions=(APITimeoutError, RateLimitError, TimeoutError),
    )
    async def _chat(self, system: str, user: str) -> str:
        """Send a chat completion request and return the assistant content."""
        logger.info(
            "llm_request",
            model=self.model,
            system_len=len(system),
            user_len=len(user),
        )
        response = await self.client.chat.completions.create(
            model=self.model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            temperature=0.3,
        )
        content = response.choices[0].message.content or ""
        logger.info("llm_response", response_len=len(content))
        return content

    @staticmethod
    def _parse_json(text: str) -> dict | None:
        """Try to extract a JSON object from LLM output."""
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            pass
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            try:
                return json.loads(text[start : end + 1])
            except json.JSONDecodeError:
                pass
        return None

    @staticmethod
    def _format_conversations(entries: list) -> str:
        """Build a text block from ConversationEntry objects."""
        lines: list[str] = []
        for i, e in enumerate(entries, 1):
            ai_reply = e.ai_reply_full[:AI_REPLY_MAX_CHARS] if e.ai_reply_full else ""
            parts = [
                f"[{i}] {e.cli_type} | {e.timestamp.isoformat()}",
                f"  项目: {e.project_name or 'N/A'}",
                f"  用户: {e.user_message}",
                f"  AI回复: {ai_reply}",
            ]
            if e.tools_used:
                parts.append(f"  工具: {', '.join(e.tools_used)}")
            lines.append("\n".join(parts))
        return "\n\n".join(lines)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def review_chunk(
        self, entries: list, chunk_id: str = ""
    ) -> ChunkReport | None:
        """Analyse a single chunk of conversation entries.

        Args:
            entries: list of ConversationEntry objects for this chunk.
            chunk_id: unique identifier for this chunk.

        Returns:
            ChunkReport or None on failure.
        """
        if not entries:
            return None

        formatted = self._format_conversations(entries)
        user_msg = f"以下是一段对话记录：\n\n{formatted}"

        raw = await self._chat(REVIEW_CHUNK_PROMPT, user_msg)
        parsed = self._parse_json(raw)

        if parsed is None:
            logger.warning("json_parse_failed, retrying extraction", chunk_id=chunk_id)
            followup = (
                "上一次回复的 JSON 格式不正确，请只输出合法的 JSON，不要包含其他文字。\n"
                f"原始回复：\n{raw}"
            )
            raw2 = await self._chat(REVIEW_CHUNK_PROMPT, followup)
            parsed = self._parse_json(raw2)

        if parsed is None:
            logger.error("json_extraction_failed", chunk_id=chunk_id)
            return None

        report = ChunkReport.from_dict(parsed)
        report.chunk_id = chunk_id
        return report

    async def review_conversations(
        self, chunks: list[list]
    ) -> list[ChunkReport]:
        """Analyze chunked conversation entries and return per-chunk reports.

        Args:
            chunks: list of lists of ConversationEntry objects, one per chunk.

        Returns:
            List of ChunkReport objects (one per successfully analysed chunk).
        """
        reports: list[ChunkReport] = []
        for idx, chunk_entries in enumerate(chunks):
            chunk_id = f"chunk_{idx}"
            logger.info("review_chunk_start", chunk=idx + 1, total=len(chunks))
            report = await self.review_chunk(chunk_entries, chunk_id=chunk_id)
            if report:
                reports.append(report)
        return reports

    async def enhance_chunk_with_search(
        self, chunk_report: ChunkReport, search_results: list[dict]
    ) -> ChunkReport:
        """Enhance a single chunk report with web search results.

        Args:
            chunk_report: The chunk report to enhance.
            search_results: list of dicts {title, url, snippet, published_date}.

        Returns:
            The same ChunkReport with recommended_resources populated.
        """
        if not search_results:
            return chunk_report

        context = (
            f"这段对话的工作主题：{chunk_report.title}\n"
            f"工作总结：{chunk_report.summary}\n\n"
            f"搜索到的文章：\n"
        )
        for sr in search_results:
            context += (
                f"- 标题: {sr.get('title', '')}\n"
                f"  URL: {sr.get('url', '')}\n"
                f"  摘要: {sr.get('snippet', '')}\n"
                f"  日期: {sr.get('published_date', '')}\n\n"
            )

        raw = await self._chat(ENHANCE_SEARCH_PROMPT, context)
        parsed = self._parse_json(raw)
        if parsed and "recommended_resources" in parsed:
            chunk_report.recommended_resources = parsed["recommended_resources"]
        else:
            logger.warning("enhance_chunk_search_failed", chunk_id=chunk_report.chunk_id)
        return chunk_report

    async def generate_cross_cutting(
        self, chunk_reports: list[ChunkReport]
    ) -> list[str]:
        """Generate cross-cutting insights from multiple chunk reports.

        Args:
            chunk_reports: All chunk reports from the day.

        Returns:
            List of cross-cutting suggestion strings.
        """
        if len(chunk_reports) < 2:
            return []

        summaries = "\n".join(
            f"- {cr.title}: {cr.summary}" for cr in chunk_reports if cr.title
        )
        user_msg = f"以下是用户今日各段对话的分析摘要：\n\n{summaries}"

        raw = await self._chat(CROSS_CUTTING_PROMPT, user_msg)
        parsed = self._parse_json(raw)
        if parsed and "cross_cutting" in parsed:
            return parsed["cross_cutting"]
        logger.warning("cross_cutting_parse_failed")
        return []

    async def generate_markdown_report(
        self,
        chunk_reports: list[ChunkReport],
        cross_cutting: list[str],
        date_str: str,
        skill_report=None,
    ) -> str:
        """Convert chunk reports into a well-formatted Markdown document.

        Structure:
            # {date} Vibe Coding 提效建议
            ## 今日工作总结
            ## Prompt 优化建议
            ## 工作流改进
            ## 代码质量观察
            ## 推荐资源
            ## 综合建议
            ## 推进 Skills (from SkillScout agent)
        """
        sections: list[str] = [f"# {date_str} Vibe Coding 提效建议\n"]

        # -- 今日工作总结 --
        sections.append("## 今日工作总结\n")
        for cr in chunk_reports:
            sections.append(f"### {cr.title}\n")
            sections.append(cr.summary or "暂无总结。")
            sections.append("")

        # -- Prompt 优化建议 --
        has_prompt = any(cr.prompt_suggestions for cr in chunk_reports)
        if has_prompt:
            sections.append("## Prompt 优化建议\n")
            for cr in chunk_reports:
                if cr.prompt_suggestions:
                    sections.append(f"### {cr.title}\n")
                    for tip in cr.prompt_suggestions:
                        sections.append(f"- {tip}")
                    sections.append("")

        # -- 工作流改进 --
        has_workflow = any(cr.workflow_improvements for cr in chunk_reports)
        if has_workflow:
            sections.append("## 工作流改进\n")
            for cr in chunk_reports:
                if cr.workflow_improvements:
                    sections.append(f"### {cr.title}\n")
                    for imp in cr.workflow_improvements:
                        sections.append(f"- {imp}")
                    sections.append("")

        # -- 代码质量观察 --
        has_code = any(cr.code_observations for cr in chunk_reports)
        if has_code:
            sections.append("## 代码质量观察\n")
            for cr in chunk_reports:
                if cr.code_observations:
                    sections.append(f"### {cr.title}\n")
                    for obs in cr.code_observations:
                        sections.append(f"- {obs}")
                    sections.append("")

        # -- 推荐资源 --
        has_resources = any(cr.recommended_resources for cr in chunk_reports)
        if has_resources:
            sections.append("## 推荐资源\n")
            for cr in chunk_reports:
                if cr.recommended_resources:
                    sections.append(f"### {cr.title}\n")
                    for res in cr.recommended_resources:
                        title = res.get("title", "Link")
                        url = res.get("url", "")
                        reason = res.get("reason", "")
                        sections.append(f"- [{title}]({url})  ")
                        if reason:
                            sections.append(f"  {reason}")
                    sections.append("")

        # -- 综合建议 --
        if cross_cutting:
            sections.append("## 综合建议\n")
            for item in cross_cutting:
                sections.append(f"- {item}")
            sections.append("")

        # -- 推进 Skills (from SkillScout agent) --
        if skill_report and skill_report.skills:
            sections.append("## 推进 Skills\n")
            skill_md = skill_report.to_markdown()
            if skill_md:
                sections.append(skill_md)
            if skill_report.summary:
                sections.append(f"\n> {skill_report.summary}\n")

        return "\n".join(sections)
