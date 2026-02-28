"""
Vibe Coding Report - Main Entry Point

CLI tool for daily AI analysis of Claude Code/Codex conversation history.
Generates Feishu documents with coaching insights.

Commands:
    report --once   One-shot report generation (used by launchd)
    report          APScheduler loop (fallback for non-launchd environments)
    review          Alias for report --once
    test-bot        Send a test message to Feishu group
    history         View today's conversation history
    install         Install launchd plist for daily scheduling
    uninstall       Uninstall launchd plist
"""

from __future__ import annotations

import argparse
import asyncio
import shutil
import subprocess
import sys
from pathlib import Path

from config import (
    FEISHU_CHAT_ID,
    REVIEW_SCHEDULE_HOUR,
    REVIEW_SCHEDULE_MINUTE,
    SERVER_PORT,
)
from utils.logger import get_logger

logger = get_logger(__name__)

_LAUNCH_AGENT_LABEL = "com.vibe-coding-report"
_LAUNCH_AGENT_PATH = Path.home() / "Library/LaunchAgents/com.vibe-coding-report.plist"


# ── Core review runner ────────────────────────────────────


async def run_daily_review_once() -> None:
    """Execute a single daily review run."""
    if not FEISHU_CHAT_ID:
        logger.warning("review_skip", reason="FEISHU_CHAT_ID not configured")
        print("Error: FEISHU_CHAT_ID not configured. Set in .env")
        return

    logger.info("review_start")
    try:
        from services.review_service import ReviewService

        service = ReviewService()
        result = await service.run_daily_review(chat_id=FEISHU_CHAT_ID)
        await service.close()

        print(f"\nReview completed!")
        print(f"  Conversations: {result.conversation_count}")
        print(f"  Document URL:  {result.doc_url or 'N/A'}")
        print(f"  Summary:       {result.summary[:200]}")
        if result.errors:
            logger.warning("review_done_with_errors", errors=result.errors)
            print(f"  Errors:        {len(result.errors)}")
            for err in result.errors:
                print(f"    - {err}")
        else:
            logger.info("review_done", doc_url=result.doc_url)
    except Exception as exc:
        logger.error("review_failed", error=str(exc))
        print(f"Review failed: {exc}")
        sys.exit(1)


# ── CLI Commands ──────────────────────────────────────────


def cmd_report(args: argparse.Namespace) -> None:
    """Run report: one-shot (--once) or scheduler loop."""

    async def _run_report_loop(once: bool) -> None:
        if once:
            await run_daily_review_once()
            return

        from apscheduler.schedulers.asyncio import AsyncIOScheduler
        from apscheduler.triggers.cron import CronTrigger

        logger.info(
            "report_scheduler_start",
            review_time=f"{REVIEW_SCHEDULE_HOUR:02d}:{REVIEW_SCHEDULE_MINUTE:02d}",
        )
        print(f"Report scheduler started (daily at {REVIEW_SCHEDULE_HOUR:02d}:{REVIEW_SCHEDULE_MINUTE:02d})")

        sched = AsyncIOScheduler()
        sched.add_job(
            run_daily_review_once,
            trigger=CronTrigger(hour=REVIEW_SCHEDULE_HOUR, minute=REVIEW_SCHEDULE_MINUTE),
            id="daily_review",
            replace_existing=True,
        )
        sched.start()

        stop_event = asyncio.Event()
        try:
            await stop_event.wait()
        except asyncio.CancelledError:
            pass
        finally:
            sched.shutdown(wait=False)
            logger.info("report_scheduler_stopped")

    asyncio.run(_run_report_loop(once=args.once))


def cmd_review(args: argparse.Namespace) -> None:
    """One-shot review (alias for report --once)."""
    asyncio.run(run_daily_review_once())


def cmd_test_bot(args: argparse.Namespace) -> None:
    """Send a test message to the Feishu group."""
    chat_id = args.chat_id or FEISHU_CHAT_ID
    if not chat_id:
        print("Error: FEISHU_CHAT_ID not configured. Use --chat-id or set in .env")
        sys.exit(1)

    async def _run():
        from services.feishu_bot_service import FeishuBotService

        bot = FeishuBotService()
        try:
            msg = args.message or "Vibe Coding Report bot is running!"
            message_id = await bot.send_text_message(chat_id=chat_id, text=msg)
            print(f"Message sent! message_id={message_id}")
        finally:
            await bot.close()

    asyncio.run(_run())


def cmd_read_history(args: argparse.Namespace) -> None:
    """Read and display conversation history."""
    from services.conversation_reader import ConversationReader

    reader = ConversationReader()
    entries = reader.read_today_sessions()

    if not entries:
        print("No conversations found for today.")
        return

    print(f"\nFound {len(entries)} conversation entries today:\n")
    for i, entry in enumerate(entries, 1):
        ts = entry.timestamp.strftime("%H:%M:%S")
        print(f"[{i}] {entry.cli_type} | {ts} | {entry.project_name}")
        print(f"    User: {entry.user_message[:100]}...")
        if entry.ai_reply_preview:
            print(f"    AI:   {entry.ai_reply_preview}")
        print()


# ── launchd install/uninstall ─────────────────────────────


def _find_python() -> str:
    """Find the best python3 executable."""
    # Prefer the currently running interpreter
    current = sys.executable
    if current and Path(current).exists():
        return current
    # Fallback
    for candidate in ["/opt/homebrew/bin/python3", "/usr/local/bin/python3", "/usr/bin/python3"]:
        if Path(candidate).exists():
            return candidate
    return "python3"


def _service_is_running() -> bool:
    """Check whether the launchd report service is loaded."""
    try:
        result = subprocess.run(
            ["launchctl", "list"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return _LAUNCH_AGENT_LABEL in result.stdout
    except Exception:
        return False


def cmd_install(args: argparse.Namespace) -> None:
    """Install launchd plist for daily report scheduling."""
    working_dir = str(Path(__file__).parent.resolve())
    python_path = _find_python()
    logs_dir = Path(working_dir) / "logs"

    # Generate plist content
    content = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>{_LAUNCH_AGENT_LABEL}</string>

    <key>ProgramArguments</key>
    <array>
        <string>{python_path}</string>
        <string>{working_dir}/main.py</string>
        <string>report</string>
        <string>--once</string>
    </array>

    <key>WorkingDirectory</key>
    <string>{working_dir}</string>

    <key>StartCalendarInterval</key>
    <dict>
        <key>Hour</key>
        <integer>{REVIEW_SCHEDULE_HOUR}</integer>
        <key>Minute</key>
        <integer>{REVIEW_SCHEDULE_MINUTE}</integer>
    </dict>

    <key>StandardOutPath</key>
    <string>{logs_dir}/report.log</string>
    <key>StandardErrorPath</key>
    <string>{logs_dir}/report.err</string>

    <key>EnvironmentVariables</key>
    <dict>
        <key>PATH</key>
        <string>/usr/local/bin:/usr/bin:/bin:/opt/homebrew/bin</string>
    </dict>
</dict>
</plist>
"""

    # Ensure LaunchAgents directory exists
    _LAUNCH_AGENT_PATH.parent.mkdir(parents=True, exist_ok=True)

    # Write plist
    _LAUNCH_AGENT_PATH.write_text(content)
    print(f"Plist written to: {_LAUNCH_AGENT_PATH}")
    print(f"  Python: {python_path}")
    print(f"  Working dir: {working_dir}")

    # Ensure logs directory exists
    logs_dir.mkdir(exist_ok=True)

    # Load the service
    try:
        subprocess.run(
            ["launchctl", "load", str(_LAUNCH_AGENT_PATH)],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if _service_is_running():
            print("Service loaded and running.")
        else:
            print("Warning: launchctl load completed but service not detected.")
    except Exception as exc:
        print(f"Warning: launchctl load failed: {exc}")

    print(f"\nDaily report scheduled at {REVIEW_SCHEDULE_HOUR:02d}:{REVIEW_SCHEDULE_MINUTE:02d}")
    print("Use 'python main.py uninstall' to remove.")


def cmd_uninstall(args: argparse.Namespace) -> None:
    """Uninstall launchd plist."""
    if _service_is_running():
        try:
            subprocess.run(
                ["launchctl", "unload", str(_LAUNCH_AGENT_PATH)],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            subprocess.run(
                ["launchctl", "remove", _LAUNCH_AGENT_LABEL],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            print("Service unloaded.")
        except Exception as exc:
            print(f"Warning: unload failed: {exc}")

    if _LAUNCH_AGENT_PATH.exists():
        _LAUNCH_AGENT_PATH.unlink()
        print(f"Plist removed: {_LAUNCH_AGENT_PATH}")
    else:
        print("Plist not found (already removed?).")

    print("Daily report uninstalled.")


# ── Argument parser ───────────────────────────────────────


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Vibe Coding Report - Daily AI analysis of Claude Code/Codex conversations"
    )
    sub = parser.add_subparsers(dest="command")

    # report
    p_report = sub.add_parser("report", help="Run report (--once for single run, default: scheduler loop)")
    p_report.add_argument("--once", action="store_true", help="Run once and exit (used by launchd)")
    p_report.set_defaults(func=cmd_report)

    # review (alias for report --once)
    p_review = sub.add_parser("review", help="Run daily review once (alias for report --once)")
    p_review.set_defaults(func=cmd_review)

    # test-bot
    p_test = sub.add_parser("test-bot", help="Send test message to Feishu group")
    p_test.add_argument("--chat-id", help="Feishu chat ID")
    p_test.add_argument("--message", "-m", help="Custom message text")
    p_test.set_defaults(func=cmd_test_bot)

    # history
    p_history = sub.add_parser("history", help="View today's conversation history")
    p_history.set_defaults(func=cmd_read_history)

    # install
    p_install = sub.add_parser("install", help="Install launchd plist for daily scheduling")
    p_install.set_defaults(func=cmd_install)

    # uninstall
    p_uninstall = sub.add_parser("uninstall", help="Uninstall launchd plist")
    p_uninstall.set_defaults(func=cmd_uninstall)

    args = parser.parse_args()
    if not args.command:
        parser.print_help()
        sys.exit(1)

    args.func(args)


if __name__ == "__main__":
    main()
