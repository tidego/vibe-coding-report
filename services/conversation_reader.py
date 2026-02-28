"""Read Claude Code and Codex conversation history from local session files."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from config import CLAUDE_HOME, CODEX_HOME
from utils.logger import get_logger

logger = get_logger(__name__)


def _norm(s: str) -> str:
    """Normalize a string for fuzzy project name comparison."""
    return s.lower().replace("-", "").replace("_", "")


@dataclass
class ConversationEntry:
    cli_type: str  # "claude_code" or "codex"
    timestamp: datetime
    session_id: str
    project_name: str
    user_message: str
    ai_reply_preview: str  # first 100 chars
    ai_reply_full: str
    model: str = ""
    cost_usd: float = 0.0
    duration_seconds: float = 0.0
    tools_used: list = field(default_factory=list)


def _extract_text(content) -> str:
    """Extract plain text from a message content field.

    Content may be a plain string or a list of content blocks such as
    ``[{"type": "text", "text": "..."}]``.
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            block.get("text", "")
            for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        ]
        return "\n".join(parts)
    return ""


def _file_mtime(path: Path) -> datetime:
    return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)


def _parse_timestamp(raw) -> Optional[datetime]:
    """Try to parse an ISO-format or epoch timestamp from an entry."""
    if raw is None:
        return None
    try:
        if isinstance(raw, (int, float)):
            # Timestamps in milliseconds are common; normalise to seconds.
            if raw > 1e12:
                raw = raw / 1000.0
            return datetime.fromtimestamp(raw, tz=timezone.utc)
        if isinstance(raw, str):
            # Python 3.9 fromisoformat does not accept trailing "Z".
            return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except (ValueError, OSError, OverflowError):
        return None
    return None


class ConversationReader:
    """Reads conversation sessions from Claude Code and Codex local stores."""

    def __init__(
        self,
        claude_home: Path = CLAUDE_HOME,
        codex_home: Path = CODEX_HOME,
    ):
        self.claude_home = claude_home
        self.claude_projects_dir = claude_home / "projects"
        self.codex_home = codex_home

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def read_all_sessions(
        self, since: Optional[datetime] = None
    ) -> list[ConversationEntry]:
        """Read all sessions, optionally filtered by date."""
        entries: list[ConversationEntry] = []
        entries.extend(self._read_claude_code_sessions(since))
        entries.extend(self._read_codex_sessions(since))
        entries.sort(key=lambda e: e.timestamp)
        return entries

    def read_today_sessions(self) -> list[ConversationEntry]:
        """Convenience: read only today's sessions."""
        today_start = datetime.now(timezone.utc).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        return self.read_all_sessions(since=today_start)

    def read_project_sessions(
        self, project_dir: str, since: Optional[datetime] = None
    ) -> list[ConversationEntry]:
        """Read sessions filtered to a specific project directory."""
        entries: list[ConversationEntry] = []

        # Claude Code: forward-generate slug, scan matching directory
        slug = self._project_dir_to_slug(project_dir)
        slug_dir = self.claude_projects_dir / slug
        if slug_dir.is_dir():
            for jsonl in slug_dir.glob("*.jsonl"):
                if since and _file_mtime(jsonl) < since:
                    continue
                try:
                    entries.extend(self._parse_claude_code_file(jsonl))
                except Exception as exc:
                    logger.warning("skip_claude_file", path=str(jsonl), error=str(exc))
        else:
            # Fallback: read all CC sessions, filter by project_name
            all_cc = self._read_claude_code_sessions(since)
            target = Path(project_dir).name
            entries.extend(e for e in all_cc if _norm(e.project_name) == _norm(target))

        # Codex: quick pre-filter by session_meta.cwd
        entries.extend(self._read_codex_sessions_for_project(project_dir, since))

        entries.sort(key=lambda e: e.timestamp)
        return entries

    def chunk_conversations(
        self,
        entries: list[ConversationEntry],
        max_chars: int | None = None,
    ) -> list[list[ConversationEntry]]:
        """Split conversation entries into chunks that fit within *max_chars*.

        Defaults to the LLM chunk character limit from config to stay
        consistent with the LLM analysis pipeline.
        """
        if max_chars is None:
            from services.llm_service import _get_chunk_char_limit
            max_chars = _get_chunk_char_limit()
        chunks: list[list[ConversationEntry]] = []
        current_chunk: list[ConversationEntry] = []
        current_size = 0

        for entry in entries:
            entry_size = len(entry.user_message) + len(entry.ai_reply_full)
            if current_chunk and current_size + entry_size > max_chars:
                chunks.append(current_chunk)
                current_chunk = []
                current_size = 0
            current_chunk.append(entry)
            current_size += entry_size

        if current_chunk:
            chunks.append(current_chunk)
        return chunks

    # ------------------------------------------------------------------
    # Claude Code parsing
    # ------------------------------------------------------------------

    def _read_claude_code_sessions(
        self, since: Optional[datetime] = None
    ) -> list[ConversationEntry]:
        entries: list[ConversationEntry] = []

        search_dirs: list[Path] = []
        if self.claude_projects_dir.is_dir():
            search_dirs.append(self.claude_projects_dir)
        if self.claude_home.is_dir():
            search_dirs.append(self.claude_home)

        seen_files: set[Path] = set()
        for base in search_dirs:
            for jsonl_path in base.rglob("*.jsonl"):
                resolved = jsonl_path.resolve()
                if resolved in seen_files:
                    continue
                seen_files.add(resolved)

                if since and _file_mtime(jsonl_path) < since:
                    continue

                try:
                    entries.extend(self._parse_claude_code_file(jsonl_path))
                except Exception as exc:
                    logger.warning(
                        "skip_claude_file",
                        path=str(jsonl_path),
                        error=str(exc),
                    )
        return entries

    def _parse_claude_code_file(
        self, path: Path
    ) -> list[ConversationEntry]:
        fallback_session_id = path.stem
        project_name = self._project_name_from_path(path)
        file_ts = _file_mtime(path)

        entries: list[ConversationEntry] = []
        pending_user_msg: Optional[str] = None
        pending_ts: datetime = file_ts
        pending_session_id: str = fallback_session_id

        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue

                entry_type = obj.get("type")

                # Skip non-conversation line types.
                if entry_type in ("file-history-snapshot", "progress"):
                    continue

                message = obj.get("message", {})
                if not isinstance(message, dict):
                    continue

                content = message.get("content", "")
                ts = _parse_timestamp(obj.get("timestamp")) or file_ts
                session_id = obj.get("sessionId", fallback_session_id)

                if entry_type == "user":
                    # User content is a plain string.
                    text = _extract_text(content)
                    # Flush any unmatched previous user message.
                    if pending_user_msg is not None:
                        entries.append(
                            ConversationEntry(
                                cli_type="claude_code",
                                timestamp=pending_ts,
                                session_id=pending_session_id,
                                project_name=project_name,
                                user_message=pending_user_msg,
                                ai_reply_preview="",
                                ai_reply_full="",
                            )
                        )
                    pending_user_msg = text
                    pending_ts = ts
                    pending_session_id = session_id

                elif entry_type == "assistant":
                    if pending_user_msg is None:
                        continue
                    # Assistant content is a list of blocks; keep type=="text"
                    # (skip "thinking", "tool_use", etc.).
                    text = _extract_text(content)
                    model = message.get("model", "")
                    tools = self._extract_tools(obj)

                    entries.append(
                        ConversationEntry(
                            cli_type="claude_code",
                            timestamp=pending_ts,
                            session_id=pending_session_id,
                            project_name=project_name,
                            user_message=pending_user_msg,
                            ai_reply_preview=text[:100],
                            ai_reply_full=text,
                            model=model,
                            tools_used=tools,
                        )
                    )
                    pending_user_msg = None

        # Trailing user message with no assistant reply.
        if pending_user_msg is not None:
            entries.append(
                ConversationEntry(
                    cli_type="claude_code",
                    timestamp=pending_ts,
                    session_id=pending_session_id,
                    project_name=project_name,
                    user_message=pending_user_msg,
                    ai_reply_preview="",
                    ai_reply_full="",
                )
            )
        return entries

    # ------------------------------------------------------------------
    # Codex parsing
    # ------------------------------------------------------------------

    def _read_codex_sessions(
        self, since: Optional[datetime] = None
    ) -> list[ConversationEntry]:
        entries: list[ConversationEntry] = []
        if not self.codex_home.is_dir():
            return entries

        # Codex stores sessions as JSONL in ~/.codex/sessions/{year}/{month}/{day}/rollout-*.jsonl
        sessions_dir = self.codex_home / "sessions"
        if sessions_dir.is_dir():
            for session_file in sessions_dir.rglob("*.jsonl"):
                if since and _file_mtime(session_file) < since:
                    continue
                try:
                    entries.extend(self._parse_codex_session_file(session_file))
                except Exception as exc:
                    logger.warning(
                        "skip_codex_file",
                        path=str(session_file),
                        error=str(exc),
                    )

        # Also try legacy format: single JSON files
        for session_file in self.codex_home.rglob("*.json"):
            if session_file.name in ("auth.json", "version.json", "config.json"):
                continue
            if since and _file_mtime(session_file) < since:
                continue
            try:
                entries.extend(self._parse_codex_legacy_file(session_file))
            except Exception:
                pass

        return entries

    def _parse_codex_session_file(self, path: Path) -> list[ConversationEntry]:
        """Parse Codex JSONL session files.

        Format: each line is {"timestamp": "...", "type": "session_meta"|"response_item", "payload": {...}}
        - session_meta: session info (id, cwd, model_provider, cli_version)
        - response_item with payload.role "user": user messages
        - response_item with payload.role "assistant": AI responses
        """
        session_id = ""
        project_name = ""
        file_ts = _file_mtime(path)

        entries: list[ConversationEntry] = []
        pending_user_msg: Optional[str] = None
        pending_ts: datetime = file_ts

        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue

                entry_type = obj.get("type", "")
                ts = _parse_timestamp(obj.get("timestamp")) or file_ts
                payload = obj.get("payload", {})
                if not isinstance(payload, dict):
                    continue

                if entry_type == "session_meta":
                    session_id = payload.get("id", path.stem)
                    cwd = payload.get("cwd", "")
                    project_name = Path(cwd).name if cwd else path.parent.name
                    continue

                if entry_type != "response_item":
                    continue

                role = payload.get("role", "")
                content = payload.get("content", [])

                # Extract text from content array: [{"type": "input_text"|"output_text", "text": "..."}]
                if isinstance(content, list):
                    text_parts = []
                    for block in content:
                        if isinstance(block, dict):
                            text = block.get("text", "")
                            if text and block.get("type") in ("input_text", "output_text", "text"):
                                text_parts.append(text)
                    text = "\n".join(text_parts)
                elif isinstance(content, str):
                    text = content
                else:
                    text = ""

                if role == "user":
                    if pending_user_msg is not None:
                        entries.append(
                            ConversationEntry(
                                cli_type="codex",
                                timestamp=pending_ts,
                                session_id=session_id,
                                project_name=project_name,
                                user_message=pending_user_msg,
                                ai_reply_preview="",
                                ai_reply_full="",
                            )
                        )
                    pending_user_msg = text
                    pending_ts = ts

                elif role == "assistant" and pending_user_msg is not None:
                    entries.append(
                        ConversationEntry(
                            cli_type="codex",
                            timestamp=pending_ts,
                            session_id=session_id,
                            project_name=project_name,
                            user_message=pending_user_msg,
                            ai_reply_preview=text[:100],
                            ai_reply_full=text,
                        )
                    )
                    pending_user_msg = None

        # Trailing user message
        if pending_user_msg is not None:
            entries.append(
                ConversationEntry(
                    cli_type="codex",
                    timestamp=pending_ts,
                    session_id=session_id,
                    project_name=project_name,
                    user_message=pending_user_msg,
                    ai_reply_preview="",
                    ai_reply_full="",
                )
            )
        return entries

    def _parse_codex_legacy_file(self, path: Path) -> list[ConversationEntry]:
        """Parse legacy Codex single-JSON session files."""
        session_id = path.stem
        project_name = path.parent.name
        file_ts = _file_mtime(path)

        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            data = json.load(fh)

        entries: list[ConversationEntry] = []
        input_messages = data.get("input-messages") or data.get("input_messages") or []
        last_reply = data.get("last-assistant-message") or data.get("last_assistant_message") or ""

        user_messages: list[str] = []
        for msg in input_messages:
            if isinstance(msg, dict) and msg.get("role") == "user":
                text = _extract_text(msg.get("content", ""))
                if text:
                    user_messages.append(text)

        reply_text = _extract_text(last_reply) if last_reply else ""

        for idx, umsg in enumerate(user_messages):
            is_last = idx == len(user_messages) - 1
            ai_full = reply_text if is_last else ""
            entries.append(
                ConversationEntry(
                    cli_type="codex",
                    timestamp=file_ts,
                    session_id=session_id,
                    project_name=project_name,
                    user_message=umsg,
                    ai_reply_preview=ai_full[:100],
                    ai_reply_full=ai_full,
                )
            )

        if not user_messages and reply_text:
            entries.append(
                ConversationEntry(
                    cli_type="codex",
                    timestamp=file_ts,
                    session_id=session_id,
                    project_name=project_name,
                    user_message="",
                    ai_reply_preview=reply_text[:100],
                    ai_reply_full=reply_text,
                )
            )
        return entries

    # ------------------------------------------------------------------
    # Project-scoped helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _project_dir_to_slug(project_dir: str) -> str:
        """Convert an absolute project path to a Claude Code slug.

        Example: /Users/john/my_project → -Users-john-my-project
        """
        return project_dir.replace("/", "-").replace("_", "-")

    def _read_codex_sessions_for_project(
        self, project_dir: str, since: Optional[datetime] = None
    ) -> list[ConversationEntry]:
        """Read Codex sessions filtered by project directory.

        Only fully parses files whose session_meta.cwd matches project_dir
        (exact prefix match to support subdirectories).
        """
        entries: list[ConversationEntry] = []
        sessions_dir = self.codex_home / "sessions"
        if not sessions_dir.is_dir():
            return entries

        normalized_dir = project_dir.rstrip("/")

        for session_file in sessions_dir.rglob("*.jsonl"):
            if since and _file_mtime(session_file) < since:
                continue

            # Quick pre-filter: only parse first line for session_meta
            try:
                cwd = self._read_codex_session_cwd(session_file)
                if cwd is None:
                    continue
                # Exact prefix match (supports subdirectories)
                if not cwd.rstrip("/").startswith(normalized_dir):
                    continue
                entries.extend(self._parse_codex_session_file(session_file))
            except Exception as exc:
                logger.warning("skip_codex_file", path=str(session_file), error=str(exc))

        return entries

    @staticmethod
    def _read_codex_session_cwd(path: Path) -> Optional[str]:
        """Read only the first line of a Codex session file to extract cwd."""
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    obj = json.loads(line)
                    if obj.get("type") == "session_meta":
                        return obj.get("payload", {}).get("cwd", "")
                    break  # first non-empty line wasn't session_meta
        except (json.JSONDecodeError, OSError):
            pass
        return None

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _project_name_from_path(path: Path) -> str:
        """Derive a human-readable project name from the JSONL path.

        Paths look like ``~/.claude/projects/<slug>/<session>.jsonl``
        where slug is e.g. ``-Users-username-myproject``.  We extract the
        last segment (``myproject``) as the project name.
        """
        parts = path.parts
        try:
            idx = parts.index("projects")
            if idx + 1 < len(parts) - 1:
                slug = parts[idx + 1]
                # Extract last segment from slug like "-Users-name-project"
                segments = [s for s in slug.split("-") if s]
                if segments:
                    return segments[-1]
                return slug
        except ValueError:
            pass
        return path.parent.name

    @staticmethod
    def _extract_tools(obj: dict) -> list[str]:
        """Pull tool names from an assistant entry if present."""
        tools: list[str] = []
        message = obj.get("message", {})
        if isinstance(message, dict):
            content = message.get("content", [])
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_use":
                        name = block.get("name", "")
                        if name and name not in tools:
                            tools.append(name)
        return tools
