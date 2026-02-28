"""Daily cleanup utilities for the report pipeline.

Called at the start of each `report --once` run to ensure a clean environment:
1. Clear chunk report cache (data/chunk_reports/*.json)
2. Rotate logs (keep recent N days, delete older)
3. Reset review_state processed_chunks (preserve last_reviewed_until)
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from utils.logger import get_logger

logger = get_logger(__name__)

# Default paths (relative to project root)
_PROJECT_ROOT = Path(__file__).parent.parent
DATA_DIR = _PROJECT_ROOT / "data"
LOGS_DIR = _PROJECT_ROOT / "logs"


def clear_chunk_cache(data_dir: Path | None = None) -> int:
    """Delete all chunk report JSON files.

    Returns:
        Number of files deleted.
    """
    chunk_dir = (data_dir or DATA_DIR) / "chunk_reports"
    if not chunk_dir.exists():
        return 0

    count = 0
    for f in chunk_dir.glob("*.json"):
        try:
            f.unlink()
            count += 1
        except OSError as exc:
            logger.warning("cleanup_delete_error", file=str(f), error=str(exc))

    if count:
        logger.info("cleanup_chunks_cleared", count=count)
    return count


def rotate_logs(logs_dir: Path | None = None, keep_days: int = 7) -> int:
    """Delete log files older than keep_days.

    Returns:
        Number of files deleted.
    """
    target_dir = logs_dir or LOGS_DIR
    if not target_dir.exists():
        return 0

    cutoff = time.time() - (keep_days * 86400)
    count = 0

    for f in target_dir.iterdir():
        if f.is_file() and f.suffix in (".log", ".err"):
            try:
                if f.stat().st_mtime < cutoff:
                    f.unlink()
                    count += 1
            except OSError as exc:
                logger.warning("cleanup_log_error", file=str(f), error=str(exc))

    if count:
        logger.info("cleanup_logs_rotated", count=count, keep_days=keep_days)
    return count


def reset_review_state(data_dir: Path | None = None) -> None:
    """Clear processed_chunks from review_state.json, preserving last_reviewed_until."""
    state_file = (data_dir or DATA_DIR) / "review_state.json"
    if not state_file.exists():
        return

    try:
        data = json.loads(state_file.read_text())
    except (json.JSONDecodeError, OSError):
        return

    # Preserve only the timestamp, clear chunk tracking
    cleaned = {
        "last_reviewed_until": data.get("last_reviewed_until"),
    }
    state_file.write_text(json.dumps(cleaned, indent=2, default=str))
    logger.info("cleanup_state_reset")


def daily_cleanup(
    data_dir: Path | None = None,
    logs_dir: Path | None = None,
    keep_days: int = 7,
) -> None:
    """Run all cleanup tasks. Called at the start of report --once.

    Args:
        data_dir: Override data directory path.
        logs_dir: Override logs directory path.
        keep_days: Number of days of logs to keep.
    """
    logger.info("daily_cleanup_start")

    chunks_cleared = clear_chunk_cache(data_dir)
    logs_rotated = rotate_logs(logs_dir, keep_days)
    reset_review_state(data_dir)

    logger.info(
        "daily_cleanup_done",
        chunks_cleared=chunks_cleared,
        logs_rotated=logs_rotated,
    )
