"""Persistent state tracking for the review pipeline.

Stores the last-reviewed timestamp and full-reanalyze flag in a JSON file
under ``data/review_state.json`` so incremental reviews can avoid
re-processing conversations that have already been analysed.

Also tracks per-chunk progress in ``data/chunk_reports/`` so that a
full-reanalyze run can be resumed after interruption.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from utils.logger import get_logger

logger = get_logger(__name__)

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
CHUNK_REPORTS_DIR = DATA_DIR / "chunk_reports"


class ReviewState:
    """Read/write ``data/review_state.json``."""

    def __init__(self, path: Path | None = None):
        self._path = path or (DATA_DIR / "review_state.json")

    # ── persistence ──────────────────────────────────────────

    def load(self) -> dict:
        if not self._path.exists():
            return {}
        try:
            return json.loads(self._path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            logger.warning("review_state_load_error", error=str(exc))
            return {}

    def save(self, state: dict) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(
            json.dumps(state, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    # ── properties ───────────────────────────────────────────

    @property
    def last_reviewed_until(self) -> Optional[datetime]:
        raw = self.load().get("last_reviewed_until")
        if raw is None:
            return None
        try:
            return datetime.fromisoformat(raw)
        except (ValueError, TypeError):
            return None

    @property
    def full_reanalyze_done(self) -> bool:
        return bool(self.load().get("full_reanalyze_done", False))

    @property
    def processed_chunks(self) -> list[str]:
        """Return the list of already-processed chunk IDs."""
        return self.load().get("processed_chunks", [])

    # ── mutations ────────────────────────────────────────────

    def mark_reviewed(self, until: datetime) -> None:
        state = self.load()
        state["last_reviewed_until"] = until.isoformat()
        self.save(state)
        logger.info("review_state_updated", last_reviewed_until=until.isoformat())

    def mark_full_done(self) -> None:
        state = self.load()
        state["full_reanalyze_done"] = True
        self.save(state)
        logger.info("review_state_full_reanalyze_done")

    def mark_chunk_processed(self, chunk_id: str, chunk_report_dict: dict) -> None:
        """Persist a chunk report to disk and record its ID in the state file."""
        # Save chunk report JSON
        CHUNK_REPORTS_DIR.mkdir(parents=True, exist_ok=True)
        report_path = CHUNK_REPORTS_DIR / f"{chunk_id}.json"
        report_path.write_text(
            json.dumps(chunk_report_dict, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

        # Update processed_chunks list in state
        state = self.load()
        processed = state.get("processed_chunks", [])
        if chunk_id not in processed:
            processed.append(chunk_id)
        state["processed_chunks"] = processed
        self.save(state)
        logger.info("chunk_processed", chunk_id=chunk_id)

    def load_chunk_report(self, chunk_id: str) -> dict | None:
        """Load a previously saved chunk report from disk."""
        report_path = CHUNK_REPORTS_DIR / f"{chunk_id}.json"
        if not report_path.exists():
            return None
        try:
            return json.loads(report_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            logger.warning("chunk_report_load_error", chunk_id=chunk_id, error=str(exc))
            return None

    def clear_chunk_progress(self) -> None:
        """Remove chunk progress data after a successful review run."""
        # Remove chunk report files
        if CHUNK_REPORTS_DIR.exists():
            for f in CHUNK_REPORTS_DIR.glob("*.json"):
                f.unlink(missing_ok=True)
            try:
                CHUNK_REPORTS_DIR.rmdir()
            except OSError:
                pass

        # Remove processed_chunks from state
        state = self.load()
        state.pop("processed_chunks", None)
        self.save(state)
        logger.info("chunk_progress_cleared")
