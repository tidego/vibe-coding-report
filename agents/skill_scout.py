"""SkillScout agent: searches for Claude Code skills, MCP servers, and tools."""

from __future__ import annotations

from dataclasses import dataclass, field

from agents.base import Agent
from services.llm_service import LLMService
from services.prompts.skill_scout import SKILL_SCOUT_PROMPT
from utils.logger import get_logger

logger = get_logger(__name__)

# ── Tool definitions (OpenAI function calling schema) ──

RUN_COMMAND_TOOL = {
    "type": "function",
    "function": {
        "name": "run_command",
        "description": "Execute a readonly shell command to search for skills, packages, or inspect configuration files.",
        "parameters": {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": "The shell command to execute (must be readonly).",
                }
            },
            "required": ["command"],
        },
    },
}

FINISH_TOOL = {
    "type": "function",
    "function": {
        "name": "finish",
        "description": "Finish the exploration and return the skill report.",
        "parameters": {
            "type": "object",
            "properties": {
                "skills": {
                    "type": "array",
                    "description": "List of recommended skills/tools.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string", "description": "Skill or tool name"},
                            "install_command": {"type": "string", "description": "How to install"},
                            "use_case": {"type": "string", "description": "When to use this"},
                            "reason": {"type": "string", "description": "Why recommended based on today's work"},
                        },
                        "required": ["name", "use_case", "reason"],
                    },
                },
                "summary": {
                    "type": "string",
                    "description": "Brief summary of exploration findings.",
                },
            },
            "required": ["skills", "summary"],
        },
    },
}


@dataclass
class SkillReport:
    """Structured output from SkillScout."""

    skills: list[dict] = field(default_factory=list)
    summary: str = ""

    @staticmethod
    def parse(raw: dict) -> SkillReport:
        return SkillReport(
            skills=raw.get("skills", []),
            summary=raw.get("summary", raw.get("text", "")),
        )

    def to_markdown(self) -> str:
        """Format as Markdown for inclusion in the daily report."""
        if not self.skills:
            return ""

        lines = []
        for skill in self.skills:
            name = skill.get("name", "Unknown")
            install = skill.get("install_command", "")
            use_case = skill.get("use_case", "")
            reason = skill.get("reason", "")

            lines.append(f"### {name}\n")
            if use_case:
                lines.append(f"**适用场景**: {use_case}")
            if reason:
                lines.append(f"**推荐理由**: {reason}")
            if install:
                lines.append(f"**安装**: `{install}`")
            lines.append("")

        return "\n".join(lines)


class SkillScout(Agent):
    """Skill exploration agent: searches for Claude Code skills and MCP servers.

    Uses a terminal to run readonly commands (npx, npm search, cat, etc.)
    and returns a structured SkillReport.
    """

    def __init__(self, llm: LLMService, max_rounds: int = 5):
        super().__init__(
            llm=llm,
            system_prompt=SKILL_SCOUT_PROMPT,
            tools=[RUN_COMMAND_TOOL, FINISH_TOOL],
            max_rounds=max_rounds,
            cmd_timeout=30,
            total_timeout=120,
        )

    async def run(self, topics: list[str]) -> SkillReport:
        """Run skill exploration based on today's work topics.

        Args:
            topics: List of topics from today's conversation analysis.

        Returns:
            SkillReport with recommended skills and summary.
        """
        context = (
            f"今天的工作主题: {', '.join(topics)}\n\n"
            "请根据这些主题搜索有用的 Claude Code skills、MCP servers 和开发工具，"
            "帮助用户提升工作效率。"
        )

        logger.info("skill_scout_start", topics=topics)
        raw = await self.run_loop(context)
        report = SkillReport.parse(raw)
        logger.info(
            "skill_scout_done",
            skills_found=len(report.skills),
        )
        return report
