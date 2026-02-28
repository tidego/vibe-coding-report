"""
Feishu Document Service

Create cloud documents, write Markdown content, set permissions.

Features:
- tenant_access_token acquisition with caching
- Document creation, block appending, permission setting
- Official convert API with local markdown fallback
- Token bucket rate limiting
- Exponential backoff retry
"""

import asyncio
import logging
import random
import re
import time
from datetime import datetime, timedelta
from typing import Any, Optional

import httpx

from config import (
    FEISHU_API_BATCH_INTERVAL_MS,
    FEISHU_API_BATCH_SIZE,
    FEISHU_API_BURST,
    FEISHU_API_MAX_RETRIES,
    FEISHU_API_QPS,
    FEISHU_APP_ID,
    FEISHU_APP_SECRET,
    FEISHU_DOC_CONVERT_REQUIRED,
    FEISHU_DOC_PUBLIC_ENTITY,
    FEISHU_OPEN_API_BASE,
    FEISHU_TENANT_DOMAIN,
)
from utils.rate_limiter import TokenBucket

logger = logging.getLogger(__name__)


class FeishuAPIError(Exception):
    """Feishu API error."""

    def __init__(self, code: int, msg: str, api_path: str = ""):
        self.code = code
        self.msg = msg
        self.api_path = api_path
        super().__init__(f"Feishu API error [{code}] at {api_path}: {msg}")


class FeishuDocService:
    """Feishu document service for creating and writing cloud documents."""

    def __init__(self):
        self.app_id = FEISHU_APP_ID
        self.app_secret = FEISHU_APP_SECRET
        self.base_url = FEISHU_OPEN_API_BASE
        self.public_entity = FEISHU_DOC_PUBLIC_ENTITY
        self.tenant_domain = FEISHU_TENANT_DOMAIN
        self.max_retries = FEISHU_API_MAX_RETRIES
        self.batch_size = FEISHU_API_BATCH_SIZE
        self.batch_interval_ms = FEISHU_API_BATCH_INTERVAL_MS

        self._limiter = TokenBucket(rate=float(FEISHU_API_QPS), burst=FEISHU_API_BURST)
        self._token_cache: Optional[str] = None
        self._token_expire_time: Optional[datetime] = None
        self._client = httpx.AsyncClient(timeout=30.0)

    async def close(self):
        """Close the HTTP client."""
        await self._client.aclose()

    async def get_tenant_access_token(self) -> str:
        """Get tenant_access_token with caching (expire - 300s buffer)."""
        now = datetime.now()
        if self._token_cache and self._token_expire_time and now < self._token_expire_time:
            return self._token_cache

        data = await self._request(
            method="POST",
            path="/auth/v3/tenant_access_token/internal",
            json_data={"app_id": self.app_id, "app_secret": self.app_secret},
            use_token=False,
        )

        token = data.get("tenant_access_token", "")
        if not token:
            raise FeishuAPIError(
                code=-1,
                msg="Empty tenant_access_token",
                api_path="/auth/v3/tenant_access_token/internal",
            )

        expire_seconds = data.get("expire", 7200)
        self._token_cache = token
        self._token_expire_time = now + timedelta(seconds=expire_seconds - 300)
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
                        logger.warning("Feishu API rate limited, retrying (attempt=%d, path=%s)", attempt, path)
                        await asyncio.sleep(delay)
                        continue
                    raise FeishuAPIError(code=99991400, msg="Rate limit exceeded after max retries", api_path=path)

                # Non-2xx without standard Feishu JSON error body
                if resp.status_code >= 400 and data.get("code") is None:
                    if attempt < self.max_retries and resp.status_code in (500, 502, 503, 504):
                        delay = (2 ** attempt) + random.uniform(0, 0.3)
                        await asyncio.sleep(delay)
                        continue
                    body_preview = (resp.text or "").strip().replace("\n", " ")[:200]
                    raise FeishuAPIError(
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
                    raise FeishuAPIError(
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
                raise FeishuAPIError(code=-1, msg=f"HTTP error: {e!s}", api_path=path) from e

        raise FeishuAPIError(code=-1, msg="Max retries exceeded", api_path=path)

    # ── Document Operations ────────────────────────────────────

    async def create_document(self, title: str) -> str:
        """Create a Feishu document, return document_id."""
        data = await self._request(method="POST", path="/docx/v1/documents", json_data={"title": title})
        doc_id = data.get("data", {}).get("document", {}).get("document_id", "")
        if not doc_id:
            raise FeishuAPIError(code=-1, msg="Empty document_id", api_path="/docx/v1/documents")
        logger.info("Feishu document created: document_id=%s, title=%s", doc_id, title)
        return doc_id

    async def get_root_block_id(self, document_id: str) -> str:
        """Get the root block ID of a document."""
        data = await self._request(
            method="GET",
            path=f"/docx/v1/documents/{document_id}/blocks",
            params={"page_size": 1},
        )
        for item in data.get("data", {}).get("items", []):
            if item.get("block_type") == 1:
                return item.get("block_id", document_id)
        return document_id

    async def append_blocks(self, document_id: str, parent_block_id: str, blocks: list[dict[str, Any]]) -> None:
        """Append blocks in batches (batch_size per batch)."""
        total = len(blocks)
        for i in range(0, total, self.batch_size):
            batch = blocks[i: i + self.batch_size]
            await self._request(
                method="POST",
                path=f"/docx/v1/documents/{document_id}/blocks/{parent_block_id}/children",
                json_data={"children": batch, "index": -1},
            )
            if i + self.batch_size < total:
                await asyncio.sleep(self.batch_interval_ms / 1000.0)

    # ── Convert API ────────────────────────────────────────────

    async def convert_content(self, content: str, content_type: str = "markdown") -> dict[str, Any]:
        """Call the official convert API, return raw data structure."""
        if content_type not in ("markdown", "html"):
            raise ValueError(f"Unsupported content_type: {content_type}")

        data = await self._request(
            method="POST",
            path="/docx/v1/documents/blocks/convert",
            json_data={"content_type": content_type, "content": content},
        )
        payload = data.get("data", {})
        if not isinstance(payload, dict):
            raise FeishuAPIError(
                code=-1,
                msg="Invalid convert response payload",
                api_path="/docx/v1/documents/blocks/convert",
            )
        return payload

    def _normalize_convert_block_for_descendant(self, raw_block: dict[str, Any]) -> Optional[dict[str, Any]]:
        """Normalize a convert API block for the descendant API."""
        if not isinstance(raw_block, dict):
            return None

        block_id = raw_block.get("block_id")
        block_type = raw_block.get("block_type")
        if not isinstance(block_id, str) or not block_id or not isinstance(block_type, int):
            return None

        children = raw_block.get("children", [])
        children_ids = [cid for cid in children if isinstance(cid, str)] if isinstance(children, list) else []

        normalized: dict[str, Any] = {
            "block_id": block_id,
            "block_type": block_type,
            "children": children_ids,
        }

        # Table block (block_type=31)
        if block_type == 31:
            table = raw_block.get("table", {})
            property_raw = table.get("property", {}) if isinstance(table, dict) else {}
            row_size = property_raw.get("row_size")
            column_size = property_raw.get("column_size")
            if not isinstance(row_size, int) or row_size <= 0 or not isinstance(column_size, int) or column_size <= 0:
                return None
            normalized["table"] = {
                "property": {"row_size": row_size, "column_size": column_size}
            }
            return normalized

        # Table cell block (block_type=32)
        if block_type == 32:
            normalized["table_cell"] = {}
            return normalized

        # Other block types: copy all content fields, strip merge_info
        for key, value in raw_block.items():
            if key in ("block_id", "block_type", "revision_id", "parent_id", "children"):
                continue
            normalized[key] = self._strip_table_merge_info(value)

        return normalized

    def _collect_subtree_ids(
        self,
        root_id: str,
        block_map: dict[str, dict[str, Any]],
    ) -> list[str]:
        """Collect all descendant block_ids by pre-order traversal (including self)."""
        if root_id not in block_map:
            return []

        ordered: list[str] = []
        seen: set[str] = set()
        stack: list[str] = [root_id]
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            ordered.append(current)

            children = block_map.get(current, {}).get("children", [])
            child_ids = [cid for cid in children if isinstance(cid, str)] if isinstance(children, list) else []
            for child_id in reversed(child_ids):
                if child_id in block_map:
                    stack.append(child_id)
        return ordered

    @staticmethod
    def _is_block_requires_children(block_type: int) -> bool:
        """Feishu requires TableCell / GridColumn / Callout to have at least one child."""
        return block_type in (16, 21, 32)

    @staticmethod
    def _empty_text_descendant(block_id: str) -> dict[str, Any]:
        return {
            "block_id": block_id,
            "block_type": 2,
            "text": {"elements": [{"text_run": {"content": ""}}]},
            "children": [],
        }

    async def append_converted_blocks(
        self,
        document_id: str,
        root_block_id: str,
        converted_data: dict[str, Any],
    ) -> int:
        """
        Append converted blocks via the descendant API.

        Uses children_id + descendants to submit parent-child relationships in one call.
        Preserves table/table_cell structure. Respects the 1000-block limit per request.
        """
        blocks = converted_data.get("blocks", [])
        first_level_ids = converted_data.get("first_level_block_ids", [])
        if not isinstance(blocks, list) or not isinstance(first_level_ids, list):
            raise FeishuAPIError(
                code=-1,
                msg="Invalid convert response: missing blocks/first_level_block_ids",
                api_path="/docx/v1/documents/blocks/convert",
            )

        block_map: dict[str, dict[str, Any]] = {}
        for block in blocks:
            if isinstance(block, dict):
                block_id = block.get("block_id")
                if isinstance(block_id, str) and block_id:
                    block_map[block_id] = block

        normalized_map: dict[str, dict[str, Any]] = {}
        for block_id, raw in block_map.items():
            normalized = self._normalize_convert_block_for_descendant(raw)
            if normalized:
                normalized_map[block_id] = normalized

        valid_root_ids = [rid for rid in first_level_ids if isinstance(rid, str) and rid in normalized_map]
        if not valid_root_ids:
            return 0

        max_descendant_per_request = 1000
        root_subtrees: dict[str, list[str]] = {
            rid: self._collect_subtree_ids(rid, normalized_map) for rid in valid_root_ids
        }
        oversized_roots = [rid for rid, ids in root_subtrees.items() if len(ids) > max_descendant_per_request]
        if oversized_roots:
            raise FeishuAPIError(
                code=-1,
                msg=f"Converted subtree exceeds 1000 descendants limit for roots: {oversized_roots}",
                api_path=f"/docx/v1/documents/{document_id}/blocks/{root_block_id}/descendant",
            )

        created_count = 0
        current_root_batch: list[str] = []
        current_descendant_ids: list[str] = []
        current_seen_ids: set[str] = set()

        async def flush_batch() -> None:
            nonlocal created_count, current_root_batch, current_descendant_ids, current_seen_ids
            if not current_root_batch or not current_descendant_ids:
                return

            descendants: list[dict[str, Any]] = []
            used_ids = set(current_descendant_ids)
            synthetic_idx = 0

            for block_id in current_descendant_ids:
                item = dict(normalized_map[block_id])
                children = item.get("children", [])
                if not isinstance(children, list):
                    children = []
                item["children"] = [cid for cid in children if isinstance(cid, str)]

                block_type = item.get("block_type")
                if isinstance(block_type, int) and self._is_block_requires_children(block_type) and not item["children"]:
                    while True:
                        synthetic_idx += 1
                        empty_id = f"{block_id}__empty_text_{synthetic_idx}"
                        if empty_id not in used_ids:
                            used_ids.add(empty_id)
                            break
                    item["children"] = [empty_id]
                    descendants.append(item)
                    descendants.append(self._empty_text_descendant(empty_id))
                    continue

                descendants.append(item)

            resp = await self._request(
                method="POST",
                path=f"/docx/v1/documents/{document_id}/blocks/{root_block_id}/descendant",
                json_data={
                    "index": -1,
                    "children_id": current_root_batch,
                    "descendants": descendants,
                },
            )

            relations = resp.get("data", {}).get("block_id_relations", [])
            if isinstance(relations, list) and relations:
                created_count += len(relations)
            else:
                created_count += len(descendants)

            current_root_batch = []
            current_descendant_ids = []
            current_seen_ids = set()

        for root_id in valid_root_ids:
            subtree_ids = root_subtrees.get(root_id, [])
            if not subtree_ids:
                continue

            new_ids = [bid for bid in subtree_ids if bid not in current_seen_ids]
            expected_size = len(current_descendant_ids) + len(new_ids)
            if current_root_batch and expected_size > max_descendant_per_request:
                await flush_batch()
                await asyncio.sleep(self.batch_interval_ms / 1000.0)
                new_ids = [bid for bid in subtree_ids if bid not in current_seen_ids]

            if root_id not in current_root_batch:
                current_root_batch.append(root_id)
            current_descendant_ids.extend(new_ids)
            current_seen_ids.update(new_ids)

        await flush_batch()

        logger.info(
            "Converted blocks appended via descendant API: first_level=%d, total=%d, created=%d",
            len(valid_root_ids), len(normalized_map), created_count,
        )
        return created_count

    # ── Permission & URL ───────────────────────────────────────

    async def set_public_permission(self, document_id: str) -> None:
        """Set document public permission."""
        await self._request(
            method="PATCH",
            path=f"/drive/v2/permissions/{document_id}/public",
            params={"type": "docx"},
            json_data={"external_access_entity": self.public_entity},
        )

    def get_document_url(self, document_id: str) -> str:
        """Get the document access URL."""
        return f"https://{self.tenant_domain}/docx/{document_id}"

    # ── Table Helpers ──────────────────────────────────────────

    @staticmethod
    def _strip_table_merge_info(value: Any) -> Any:
        """Remove read-only merge_info fields from converted table blocks recursively."""
        if isinstance(value, dict):
            cleaned: dict[str, Any] = {}
            for key, item in value.items():
                if key == "merge_info":
                    continue
                cleaned[key] = FeishuDocService._strip_table_merge_info(item)
            return cleaned
        if isinstance(value, list):
            return [FeishuDocService._strip_table_merge_info(item) for item in value]
        return value

    @staticmethod
    def _normalize_table_rows(rows: Any) -> list[list[str]]:
        if not isinstance(rows, list):
            return []
        normalized = []
        max_cols = 0
        for row in rows:
            if isinstance(row, list):
                row_cells = [str(cell) if cell is not None else "" for cell in row]
            else:
                row_cells = [str(row) if row is not None else ""]
            normalized.append(row_cells)
            max_cols = max(max_cols, len(row_cells))
        if max_cols == 0:
            return []
        for row in normalized:
            if len(row) < max_cols:
                row.extend([""] * (max_cols - len(row)))
        return normalized

    @staticmethod
    def _is_custom_table_block(block: dict[str, Any]) -> bool:
        return isinstance(block, dict) and block.get("_custom_block_type") == "table"

    async def _append_single_table(
        self,
        document_id: str,
        parent_block_id: str,
        table_block: dict[str, Any],
    ) -> None:
        rows = self._normalize_table_rows(table_block.get("rows"))
        if not rows:
            return

        row_size = len(rows)
        column_size = len(rows[0])

        create_resp = await self._request(
            method="POST",
            path=f"/docx/v1/documents/{document_id}/blocks/{parent_block_id}/children",
            json_data={
                "children": [{
                    "block_type": 31,
                    "table": {"property": {"row_size": row_size, "column_size": column_size}},
                }],
                "index": -1,
            },
        )

        created_items = create_resp.get("data", {}).get("children", [])
        if not created_items:
            return

        table_item = created_items[0]
        cell_ids = table_item.get("children") or table_item.get("table", {}).get("cells", [])
        if not isinstance(cell_ids, list) or not cell_ids:
            return

        flattened = [cell for row in rows for cell in row]
        total_cells = min(len(cell_ids), len(flattened))
        for idx in range(total_cells):
            content = flattened[idx]
            if not content:
                continue

            is_header = idx < column_size
            text_run: dict[str, Any] = {"content": content[:1000]}
            if is_header:
                text_run["text_element_style"] = {"bold": True}

            await self._request(
                method="POST",
                path=f"/docx/v1/documents/{document_id}/blocks/{cell_ids[idx]}/children",
                json_data={
                    "children": [{
                        "block_type": 2,
                        "text": {"elements": [{"text_run": text_run}]},
                    }],
                    "index": -1,
                },
            )

    async def append_mixed_blocks(
        self, document_id: str, parent_block_id: str, blocks: list[dict[str, Any]]
    ) -> None:
        """Append mixed content: plain blocks via batch append, custom tables individually."""
        plain_blocks: list[dict[str, Any]] = []
        for block in blocks:
            if self._is_custom_table_block(block):
                if plain_blocks:
                    await self.append_blocks(document_id, parent_block_id, plain_blocks)
                    plain_blocks = []
                await self._append_single_table(document_id, parent_block_id, block)
            else:
                plain_blocks.append(block)

        if plain_blocks:
            await self.append_blocks(document_id, parent_block_id, plain_blocks)

    # ── One-Stop Report Creation ───────────────────────────────

    async def create_report_document(self, title: str, markdown_content: str) -> tuple[str, str]:
        """
        One-stop: create doc, convert markdown, append blocks, set permission.

        Tries the official convert API first.
        Falls back to local markdown parser if convert fails (unless FEISHU_DOC_CONVERT_REQUIRED).

        Returns:
            (document_id, document_url)
        """
        try:
            render_mode = "feishu_convert_api"
            doc_id: Optional[str] = None
            created_count = 0

            try:
                converted = await self.convert_content(content=markdown_content, content_type="markdown")
                doc_id = await self.create_document(title=title)
                root_block_id = await self.get_root_block_id(doc_id)
                created_count = await self.append_converted_blocks(doc_id, root_block_id, converted)
            except Exception as e:
                if FEISHU_DOC_CONVERT_REQUIRED:
                    raise
                logger.warning(
                    "Feishu official convert pipeline failed, fallback to local markdown parser: %s", e,
                )
                render_mode = "local_markdown_parser"
                blocks = markdown_to_feishu_blocks(markdown_content)
                doc_id = await self.create_document(title=title)
                root_block_id = await self.get_root_block_id(doc_id)
                await self.append_blocks(doc_id, root_block_id, blocks)
                created_count = len(blocks)

            if not doc_id:
                raise FeishuAPIError(code=-1, msg="Document creation failed", api_path="/docx/v1/documents")

            await self.set_public_permission(doc_id)
            doc_url = self.get_document_url(doc_id)

            logger.info(
                "Feishu report document created: id=%s, url=%s, blocks=%d, mode=%s",
                doc_id, doc_url, created_count, render_mode,
            )
            return doc_id, doc_url
        finally:
            await self.close()


# ── Markdown to Feishu Blocks (Local Fallback) ────────────────


def _text_block(content: str) -> dict[str, Any]:
    """Plain text block (block_type=2)."""
    return {"block_type": 2, "text": {"elements": [{"text_run": {"content": content}}]}}


def _heading1_block(content: str) -> dict[str, Any]:
    """Heading 1 block (block_type=3)."""
    return {"block_type": 3, "heading1": {"elements": [{"text_run": {"content": content}}]}}


def _heading2_block(content: str) -> dict[str, Any]:
    """Heading 2 block (block_type=4)."""
    return {"block_type": 4, "heading2": {"elements": [{"text_run": {"content": content}}]}}


def _heading3_block(content: str) -> dict[str, Any]:
    """Heading 3 block (block_type=5)."""
    return {"block_type": 5, "heading3": {"elements": [{"text_run": {"content": content}}]}}


def _bullet_block(content: str) -> dict[str, Any]:
    """Bullet list block (block_type=12)."""
    return {"block_type": 12, "bullet": {"elements": [{"text_run": {"content": content}}]}}


def _ordered_block(content: str) -> dict[str, Any]:
    """Ordered list block (block_type=13)."""
    return {"block_type": 13, "ordered": {"elements": [{"text_run": {"content": content}}]}}


def _bold_text_block(content: str) -> dict[str, Any]:
    """Bold text block with optional key:value split."""
    parts = content.split(":", 1) if ":" in content else content.split("\uff1a", 1)
    if len(parts) == 2:
        return {
            "block_type": 2,
            "text": {
                "elements": [
                    {"text_run": {"content": f"{parts[0].strip()}: ", "text_element_style": {"bold": True}}},
                    {"text_run": {"content": parts[1].strip()}},
                ],
            },
        }
    return {"block_type": 2, "text": {"elements": [{"text_run": {"content": content, "text_element_style": {"bold": True}}}]}}


def _divider_block() -> dict[str, Any]:
    """Divider block (block_type=22)."""
    return {"block_type": 22, "divider": {}}


def _code_block(content: str) -> dict[str, Any]:
    """Code block (block_type=14)."""
    return {
        "block_type": 14,
        "code": {
            "elements": [{"text_run": {"content": content}}],
        },
    }


def markdown_to_feishu_blocks(markdown: str) -> list[dict[str, Any]]:
    """
    Convert Markdown text to Feishu document blocks.

    Supports: # h1, ## h2, ### h3, - bullet, 1. ordered, **bold**, --- divider,
    code blocks (``` ... ```), plain text.
    """
    blocks: list[dict[str, Any]] = []
    lines = markdown.strip().split("\n")
    i = 0

    while i < len(lines):
        stripped = lines[i].strip()

        # Empty line
        if not stripped:
            i += 1
            continue

        # Code block
        if stripped.startswith("```"):
            code_lines: list[str] = []
            i += 1
            while i < len(lines):
                if lines[i].strip().startswith("```"):
                    i += 1
                    break
                code_lines.append(lines[i])
                i += 1
            if code_lines:
                blocks.append(_code_block("\n".join(code_lines)))
            continue

        # Divider
        if stripped in ("---", "***", "___"):
            blocks.append(_divider_block())
            i += 1
            continue

        # Headings (check ### before ## before #)
        if stripped.startswith("### "):
            blocks.append(_heading3_block(stripped[4:].strip()))
            i += 1
            continue
        if stripped.startswith("## "):
            blocks.append(_heading2_block(stripped[3:].strip()))
            i += 1
            continue
        if stripped.startswith("# "):
            blocks.append(_heading1_block(stripped[2:].strip()))
            i += 1
            continue

        # Ordered list (1. 2. 3. ...)
        ordered_match = re.match(r"^(\d+)\.\s+(.+)$", stripped)
        if ordered_match:
            content = ordered_match.group(2).strip()
            if content:
                blocks.append(_ordered_block(content))
                i += 1
                continue

        # Bullet list
        if stripped.startswith("- ") or stripped.startswith("* "):
            blocks.append(_bullet_block(stripped[2:].strip()))
            i += 1
            continue

        # Bold line (**xxx**: yyy)
        if stripped.startswith("**") and ("**:" in stripped or "**\uff1a" in stripped):
            content = stripped.replace("**", "")
            blocks.append(_bold_text_block(content))
            i += 1
            continue

        # Plain text
        blocks.append(_text_block(stripped))
        i += 1

    return blocks
