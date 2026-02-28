"""
Feishu Bot Messaging Service

Send messages to Feishu groups via the self-built app API.
Supports text, rich text (post), interactive cards, and reply messages.
"""

import asyncio
import json
import logging
import random
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import httpx

from config import (
    FEISHU_API_BURST,
    FEISHU_API_MAX_RETRIES,
    FEISHU_API_QPS,
    FEISHU_APP_ID,
    FEISHU_APP_SECRET,
    FEISHU_OPEN_API_BASE,
)
from utils.rate_limiter import TokenBucket

logger = logging.getLogger(__name__)


# Shared token cache across FeishuDocService and FeishuBotService
_shared_token_cache: Optional[str] = None
_shared_token_expire_time: Optional[datetime] = None
_shared_token_lock: Optional[asyncio.Lock] = None


def _get_token_lock() -> asyncio.Lock:
    """Lazy-init the token lock inside the running event loop (Python 3.9 compat)."""
    global _shared_token_lock
    if _shared_token_lock is None:
        _shared_token_lock = asyncio.Lock()
    return _shared_token_lock


class FeishuBotService:
    """Feishu bot messaging service using the self-built app API."""

    def __init__(self):
        self.app_id = FEISHU_APP_ID
        self.app_secret = FEISHU_APP_SECRET
        self.base_url = FEISHU_OPEN_API_BASE
        self.max_retries = FEISHU_API_MAX_RETRIES

        # IM APIs typically allow higher QPS; use the same config values
        self._limiter = TokenBucket(rate=float(FEISHU_API_QPS), burst=FEISHU_API_BURST)
        self._client = httpx.AsyncClient(timeout=30.0)

    async def close(self):
        """Close the HTTP client."""
        await self._client.aclose()

    async def get_tenant_access_token(self) -> str:
        """Get tenant_access_token with shared caching (expire - 300s buffer)."""
        global _shared_token_cache, _shared_token_expire_time

        async with _get_token_lock():
            now = datetime.now()
            if _shared_token_cache and _shared_token_expire_time and now < _shared_token_expire_time:
                return _shared_token_cache

            data = await self._request(
                method="POST",
                path="/auth/v3/tenant_access_token/internal",
                json_data={"app_id": self.app_id, "app_secret": self.app_secret},
                use_token=False,
            )

            token = data.get("tenant_access_token", "")
            if not token:
                raise FeishuBotError(
                    code=-1,
                    msg="Empty tenant_access_token",
                    api_path="/auth/v3/tenant_access_token/internal",
                )

            expire_seconds = data.get("expire", 7200)
            _shared_token_cache = token
            _shared_token_expire_time = now + timedelta(seconds=expire_seconds - 300)
            return token

    async def _request(
        self,
        method: str,
        path: str,
        json_data: Optional[dict[str, Any]] = None,
        params: Optional[dict[str, Any]] = None,
        use_token: bool = True,
    ) -> dict[str, Any]:
        """Unified request method with rate limiting and retry."""
        url = f"{self.base_url}{path}"

        for attempt in range(self.max_retries + 1):
            await self._limiter.acquire()

            headers = {"Content-Type": "application/json; charset=utf-8"}
            if use_token:
                token = await self.get_tenant_access_token()
                headers["Authorization"] = f"Bearer {token}"

            try:
                resp = await self._client.request(
                    method=method, url=url, json=json_data, params=params, headers=headers,
                )
                try:
                    data = resp.json()
                except ValueError:
                    data = {}

                # 429 rate limit
                if resp.status_code == 429 or data.get("code") == 99991400:
                    if attempt < self.max_retries:
                        delay = float(resp.headers.get("Retry-After", (2 ** attempt) + random.uniform(0, 0.3)))
                        logger.warning("Feishu IM API rate limited, retrying (attempt=%d, path=%s)", attempt, path)
                        await asyncio.sleep(delay)
                        continue
                    raise FeishuBotError(code=99991400, msg="Rate limit exceeded after max retries", api_path=path)

                # Non-2xx without standard Feishu JSON error body
                if resp.status_code >= 400 and data.get("code") is None:
                    if attempt < self.max_retries and resp.status_code in (500, 502, 503, 504):
                        delay = (2 ** attempt) + random.uniform(0, 0.3)
                        await asyncio.sleep(delay)
                        continue
                    body_preview = (resp.text or "").strip().replace("\n", " ")[:200]
                    raise FeishuBotError(
                        code=resp.status_code,
                        msg=f"HTTP {resp.status_code} {body_preview}".strip(),
                        api_path=path,
                    )

                # Feishu business error
                if data.get("code") != 0:
                    if attempt < self.max_retries and data.get("code") in (99991671, 99991672):
                        delay = (2 ** attempt) + random.uniform(0, 0.3)
                        await asyncio.sleep(delay)
                        continue
                    raise FeishuBotError(
                        code=data.get("code"),
                        msg=data.get("msg", "Unknown error"),
                        api_path=path,
                    )

                return data

            except httpx.HTTPError as e:
                if attempt < self.max_retries:
                    delay = (2 ** attempt) + random.uniform(0, 0.3)
                    await asyncio.sleep(delay)
                    continue
                raise FeishuBotError(code=-1, msg=f"HTTP error: {e!s}", api_path=path) from e

        raise FeishuBotError(code=-1, msg="Max retries exceeded", api_path=path)

    # ── Message Sending ────────────────────────────────────────

    async def send_text_message(self, chat_id: str, text: str) -> str:
        """Send a text message to a group chat. Returns message_id."""
        data = await self._request(
            method="POST",
            path="/im/v1/messages",
            params={"receive_id_type": "chat_id"},
            json_data={
                "receive_id": chat_id,
                "msg_type": "text",
                "content": json.dumps({"text": text}),
            },
        )
        message_id = data.get("data", {}).get("message_id", "")
        logger.info("Text message sent: chat_id=%s, message_id=%s", chat_id, message_id)
        return message_id

    async def send_rich_text(self, chat_id: str, title: str, content_blocks: list) -> str:
        """
        Send a rich text (post) message. Returns message_id.

        Args:
            chat_id: Target chat ID.
            title: Message title.
            content_blocks: List of content block lists. Each inner list is a line
                containing tag dicts like {"tag": "text", "text": "..."}.
        """
        post_content = {
            "zh_cn": {
                "title": title,
                "content": content_blocks,
            }
        }
        data = await self._request(
            method="POST",
            path="/im/v1/messages",
            params={"receive_id_type": "chat_id"},
            json_data={
                "receive_id": chat_id,
                "msg_type": "post",
                "content": json.dumps({"post": post_content}),
            },
        )
        message_id = data.get("data", {}).get("message_id", "")
        logger.info("Rich text message sent: chat_id=%s, title=%s, message_id=%s", chat_id, title, message_id)
        return message_id

    async def send_card_message(self, chat_id: str, card_content: dict) -> str:
        """Send an interactive card message. Returns message_id."""
        data = await self._request(
            method="POST",
            path="/im/v1/messages",
            params={"receive_id_type": "chat_id"},
            json_data={
                "receive_id": chat_id,
                "msg_type": "interactive",
                "content": json.dumps(card_content),
            },
        )
        message_id = data.get("data", {}).get("message_id", "")
        logger.info("Card message sent: chat_id=%s, message_id=%s", chat_id, message_id)
        return message_id

    async def reply_message(self, message_id: str, text: str) -> str:
        """Reply to a specific message. Returns the reply message_id."""
        data = await self._request(
            method="POST",
            path=f"/im/v1/messages/{message_id}/reply",
            json_data={
                "msg_type": "text",
                "content": json.dumps({"text": text}),
            },
        )
        reply_id = data.get("data", {}).get("message_id", "")
        logger.info("Reply sent: original=%s, reply=%s", message_id, reply_id)
        return reply_id

    async def get_chat_list(self) -> list[dict]:
        """Get the bot's chat/group list."""
        all_chats: list[dict] = []
        page_token: Optional[str] = None

        while True:
            params: dict[str, Any] = {"page_size": 100}
            if page_token:
                params["page_token"] = page_token

            data = await self._request(method="GET", path="/im/v1/chats", params=params)

            items = data.get("data", {}).get("items", [])
            all_chats.extend(items)

            if not data.get("data", {}).get("has_more", False):
                break
            page_token = data.get("data", {}).get("page_token")
            if not page_token:
                break

        logger.info("Retrieved %d chats", len(all_chats))
        return all_chats

    # ── Notification Templates ─────────────────────────────────

    async def send_task_notification(
        self,
        chat_id: str,
        cli_type: str,
        project: str,
        status: str,
        summary: str,
        terminal_name: Optional[str] = None,
    ) -> str:
        """
        Send a task completion notification as rich text.

        Format:
            Title: [status] cli_type . project
            Body with time, status, terminal, and details.
        """
        now = datetime.now(timezone(timedelta(hours=8)))
        time_str = now.strftime("%m-%d %H:%M")

        status_emoji = {
            "completed": "\u2705",
            "failed": "\u274c",
            "running": "\u23f3",
            "cancelled": "\u26d4",
        }.get(status.lower(), "\u2139\ufe0f")

        title = f"{status_emoji} {cli_type} \u00b7 {project}"

        lines: list[list[dict[str, Any]]] = [
            [{"tag": "text", "text": f"\u25a0 \u65f6\u95f4\uff1a{time_str}"}],
            [{"tag": "text", "text": f"\u25a0 \u72b6\u6001\uff1a{status}"}],
        ]

        if terminal_name:
            lines.append([{"tag": "text", "text": f"\u25a0 \u7ec8\u7aef\uff1a{terminal_name}"}])

        lines.append([{"tag": "text", "text": f"\u25a0 \u8be6\u60c5\uff1a{summary}"}])

        return await self.send_rich_text(chat_id=chat_id, title=title, content_blocks=lines)

    async def send_review_notification(
        self,
        chat_id: str,
        doc_url: str,
        summary: str,
    ) -> str:
        """
        Send a daily review notification with an interactive card containing a document link.
        """
        now = datetime.now(timezone(timedelta(hours=8)))
        date_str = now.strftime("%Y-%m-%d")

        card_content = {
            "config": {"wide_screen_mode": True},
            "header": {
                "title": {
                    "tag": "plain_text",
                    "content": f"\U0001f4cb Vibe Coding \u65e5\u5e38\u5ba1\u67e5\u62a5\u544a - {date_str}",
                },
                "template": "blue",
            },
            "elements": [
                {
                    "tag": "div",
                    "text": {"tag": "lark_md", "content": summary},
                },
                {"tag": "hr"},
                {
                    "tag": "action",
                    "actions": [
                        {
                            "tag": "button",
                            "text": {"tag": "plain_text", "content": "\U0001f4c4 \u67e5\u770b\u5b8c\u6574\u62a5\u544a"},
                            "url": doc_url,
                            "type": "primary",
                        }
                    ],
                },
            ],
        }

        return await self.send_card_message(chat_id=chat_id, card_content=card_content)


class FeishuBotError(Exception):
    """Feishu Bot API error."""

    def __init__(self, code: int, msg: str, api_path: str = ""):
        self.code = code
        self.msg = msg
        self.api_path = api_path
        super().__init__(f"Feishu Bot API error [{code}] at {api_path}: {msg}")
