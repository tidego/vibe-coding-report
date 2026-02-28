"""Central configuration loaded from .env — report-only subset."""

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")

# ── Feishu App ──────────────────────────────────────────────
FEISHU_APP_ID = os.getenv("FEISHU_APP_ID", "")
FEISHU_APP_SECRET = os.getenv("FEISHU_APP_SECRET", "")
FEISHU_OPEN_API_BASE = os.getenv("FEISHU_OPEN_API_BASE", "https://open.feishu.cn/open-apis")
FEISHU_DOC_PUBLIC_ENTITY = os.getenv("FEISHU_DOC_PUBLIC_ENTITY", "open")
FEISHU_TENANT_DOMAIN = os.getenv("FEISHU_TENANT_DOMAIN", "feishu.cn")
FEISHU_DOC_CONVERT_REQUIRED = os.getenv("FEISHU_DOC_CONVERT_REQUIRED", "true").lower() == "true"

# ── Feishu Rate Limit ──────────────────────────────────────
FEISHU_API_QPS = int(os.getenv("FEISHU_API_QPS", "3"))
FEISHU_API_BURST = int(os.getenv("FEISHU_API_BURST", "10"))
FEISHU_API_MAX_RETRIES = int(os.getenv("FEISHU_API_MAX_RETRIES", "3"))
FEISHU_API_BATCH_SIZE = int(os.getenv("FEISHU_API_BATCH_SIZE", "20"))
FEISHU_API_BATCH_INTERVAL_MS = int(os.getenv("FEISHU_API_BATCH_INTERVAL_MS", "200"))

# ── Feishu Bot ─────────────────────────────────────────────
FEISHU_CHAT_ID = os.getenv("FEISHU_CHAT_ID", "")

# ── LLM API ────────────────────────────────────────────────
LLM_API_KEY = os.getenv("LLM_API_KEY") or os.getenv("API_Key", "")
LLM_BASE_URL = os.getenv("LLM_BASE_URL") or os.getenv("BASE_URL", "")

# ── LLM Context ───────────────────────────────────────────
LLM_MAX_CONTEXT_TOKENS = int(os.getenv("LLM_MAX_CONTEXT_TOKENS", "60000"))
AI_REPLY_MAX_CHARS = int(os.getenv("AI_REPLY_MAX_CHARS", "500"))

# ── Exa Search ─────────────────────────────────────────────
EXA_API_KEY = os.getenv("EXA_API_KEY") or os.getenv("EXA_Key", "")

# ── Review Settings ───────────────────────────────────────
REVIEW_SCHEDULE_HOUR = int(os.getenv("REVIEW_SCHEDULE_HOUR", "0"))
REVIEW_SCHEDULE_MINUTE = int(os.getenv("REVIEW_SCHEDULE_MINUTE", "0"))
REVIEW_LOOKBACK_DAYS = int(os.getenv("REVIEW_LOOKBACK_DAYS", "1"))
REVIEW_FULL_REANALYZE = os.getenv("REVIEW_FULL_REANALYZE", "false").lower() == "true"
REVIEW_CHUNK_CONCURRENCY = int(os.getenv("REVIEW_CHUNK_CONCURRENCY", "3"))

# ── Agent Settings ────────────────────────────────────────
SKILL_SCOUT_ENABLED = os.getenv("SKILL_SCOUT_ENABLED", "true").lower() == "true"
SKILL_SCOUT_MAX_ROUNDS = int(os.getenv("SKILL_SCOUT_MAX_ROUNDS", "5"))

# ── Server (for scheduler mode) ──────────────────────────
SERVER_PORT = int(os.getenv("SERVER_PORT", "9120"))

# ── Paths ──────────────────────────────────────────────────
CLAUDE_HOME = Path.home() / ".claude"
CLAUDE_PROJECTS_DIR = CLAUDE_HOME / "projects"
CODEX_HOME = Path.home() / ".codex"
