"""Prompt templates for the LLM review pipeline."""

from services.prompts.review_chunk import REVIEW_CHUNK_PROMPT
from services.prompts.enhance_search import ENHANCE_SEARCH_PROMPT
from services.prompts.cross_cutting import CROSS_CUTTING_PROMPT
from services.prompts.skill_scout import SKILL_SCOUT_PROMPT

__all__ = [
    "REVIEW_CHUNK_PROMPT",
    "ENHANCE_SEARCH_PROMPT",
    "CROSS_CUTTING_PROMPT",
    "SKILL_SCOUT_PROMPT",
]
