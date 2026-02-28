"""Agent base class: generic agentic executor with terminal + LLM->cmd loop."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

from services.llm_service import LLMService
from utils.logger import get_logger
from utils.sandbox import validate_command

logger = get_logger(__name__)


@dataclass
class ToolCall:
    """Parsed tool call from LLM response."""

    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


class Agent:
    """Generic agentic executor: LLM -> cmd -> LLM -> cmd loop.

    Subclasses define their own system_prompt, tools, and output parsing.
    The base class owns the terminal subprocess and the execution loop.
    """

    def __init__(
        self,
        llm: LLMService,
        system_prompt: str,
        tools: list[dict],
        max_rounds: int = 5,
        cmd_timeout: int = 30,
        total_timeout: int = 120,
    ):
        self.llm = llm
        self.system_prompt = system_prompt
        self.tools = tools
        self.max_rounds = max_rounds
        self.cmd_timeout = cmd_timeout
        self.total_timeout = total_timeout
        self._process: asyncio.subprocess.Process | None = None

    async def _start_terminal(self) -> None:
        """Create a shell subprocess for command execution."""
        self._process = await asyncio.create_subprocess_shell(
            "/bin/bash",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        logger.info("agent_terminal_started", pid=self._process.pid)

    async def _stop_terminal(self) -> None:
        """Terminate the shell subprocess."""
        if self._process and self._process.returncode is None:
            self._process.terminate()
            try:
                await asyncio.wait_for(self._process.wait(), timeout=5)
            except asyncio.TimeoutError:
                self._process.kill()
            logger.info("agent_terminal_stopped")
        self._process = None

    async def _exec(self, cmd: str) -> str:
        """Validate command in sandbox, then execute in terminal.

        Returns combined stdout+stderr, truncated to 4000 chars.
        """
        if not validate_command(cmd):
            return f"[BLOCKED] Command not allowed by sandbox: {cmd}"

        try:
            proc = await asyncio.create_subprocess_shell(
                cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(), timeout=self.cmd_timeout
            )
            output = stdout.decode(errors="replace") + stderr.decode(errors="replace")
            return output[:4000]
        except asyncio.TimeoutError:
            return f"[TIMEOUT] Command timed out after {self.cmd_timeout}s: {cmd}"
        except Exception as exc:
            return f"[ERROR] {exc}"

    def _parse_tool_call(self, response: Any) -> ToolCall | None:
        """Extract tool call from OpenAI-style response."""
        choice = response.choices[0]
        message = choice.message

        if message.tool_calls:
            tc = message.tool_calls[0]
            import json
            try:
                args = json.loads(tc.function.arguments)
            except (json.JSONDecodeError, TypeError):
                args = {}
            return ToolCall(name=tc.function.name, arguments=args)
        return None

    async def run_loop(self, context: str) -> dict:
        """Core agentic loop: maintain message history, dispatch tool calls.

        Args:
            context: Initial user context to seed the conversation.

        Returns:
            dict with the agent's final result (from 'finish' tool call)
            or partial results if max_rounds/timeout exceeded.
        """
        await self._start_terminal()
        start_time = time.monotonic()

        messages = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": context},
        ]

        result: dict = {}

        try:
            for round_num in range(1, self.max_rounds + 1):
                # Check total timeout
                elapsed = time.monotonic() - start_time
                if elapsed > self.total_timeout:
                    logger.warning(
                        "agent_timeout",
                        round=round_num,
                        elapsed=elapsed,
                    )
                    break

                logger.info("agent_round", round=round_num, max=self.max_rounds)

                # LLM call with tools
                response = await self.llm.client.chat.completions.create(
                    model=self.llm.model,
                    messages=messages,
                    tools=self.tools if self.tools else None,
                    temperature=0.3,
                )

                choice = response.choices[0]
                message = choice.message

                # Append assistant message to history
                messages.append(message.model_dump())

                # Check if there are tool calls
                if not message.tool_calls:
                    # No tool call — treat text as final response
                    result = {"text": message.content or ""}
                    break

                # Process ALL tool calls in the response
                should_break = False
                for tc in message.tool_calls:
                    import json as _json
                    try:
                        tc_args = _json.loads(tc.function.arguments)
                    except (ValueError, TypeError):
                        tc_args = {}

                    if tc.function.name == "finish":
                        result = tc_args
                        logger.info("agent_finish", round=round_num)
                        # Send tool result for finish too (API requires it)
                        messages.append({
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "content": _json.dumps(tc_args),
                        })
                        should_break = True
                        break

                    if tc.function.name == "run_command":
                        cmd = tc_args.get("command", "")
                        logger.info("agent_exec", command=cmd, round=round_num)
                        output = await self._exec(cmd)

                        # Always append tool result (even if blocked)
                        messages.append({
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "content": output,
                        })
                    else:
                        logger.warning("agent_unknown_tool", tool=tc.function.name)
                        messages.append({
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "content": f"Unknown tool: {tc.function.name}",
                        })

                if should_break:
                    break
        finally:
            await self._stop_terminal()

        return result
