"""Readonly command sandbox for agent terminal execution.

Validates that commands are safe (readonly) before allowing execution.
Uses a whitelist approach: only explicitly allowed commands can run.
"""

from __future__ import annotations

import shlex

from utils.logger import get_logger

logger = get_logger(__name__)

# Commands that are allowed to execute
ALLOWED_COMMANDS = frozenset({
    "npx",
    "npm",
    "ls",
    "cat",
    "head",
    "tail",
    "find",
    "git",
    "which",
    "echo",
    "wc",
    "grep",
    "rg",
    "tree",
    "file",
    "stat",
    "du",
    "df",
    "env",
    "printenv",
    "pwd",
    "whoami",
    "uname",
    "date",
    "jq",
    "python3",
    "python",
    "node",
})

# Subcommands/flags that are never allowed even for allowed base commands
BLOCKED_PATTERNS = frozenset({
    "rm",
    "mv",
    "cp",
    "chmod",
    "chown",
    "sudo",
    "kill",
    "killall",
    "pkill",
    "mkfs",
    "dd",
    "curl",
    "wget",
    "ssh",
    "scp",
    "rsync",
    ">",
    ">>",
    "tee",
    "install",
    "uninstall",
    "publish",
    "push",
    "delete",
    "drop",
    "truncate",
})

# npm subcommands that are allowed (readonly)
ALLOWED_NPM_SUBCOMMANDS = frozenset({
    "search",
    "view",
    "info",
    "list",
    "ls",
    "show",
    "pack",
    "explain",
    "why",
    "audit",
    "outdated",
    "help",
})

# git subcommands that are allowed (readonly)
ALLOWED_GIT_SUBCOMMANDS = frozenset({
    "log",
    "status",
    "diff",
    "show",
    "branch",
    "tag",
    "remote",
    "config",
    "ls-files",
    "ls-tree",
    "cat-file",
    "rev-parse",
    "describe",
    "shortlog",
    "blame",
    "stash",
})


def validate_command(cmd: str) -> bool:
    """Validate that a command is readonly and in the whitelist.

    Args:
        cmd: Shell command string to validate.

    Returns:
        True if the command is allowed, False otherwise.
    """
    if not cmd or not cmd.strip():
        return False

    # Strip harmless stderr suppression before checking redirects
    # Patterns like `2>/dev/null`, `2>&1` are safe
    import re
    sanitized_cmd = re.sub(r'\d*>/dev/null', '', cmd)
    sanitized_cmd = re.sub(r'\d*>&\d+', '', sanitized_cmd)

    # Check for blocked patterns anywhere in the command
    cmd_lower = cmd.lower()
    for pattern in BLOCKED_PATTERNS:
        # Check for output redirection operators
        if pattern in (">", ">>", "tee"):
            if pattern in sanitized_cmd:
                logger.warning("sandbox_blocked_redirect", command=cmd, pattern=pattern)
                return False
        # Check for blocked commands as standalone tokens
        else:
            # Split on common separators to find standalone tokens
            tokens = cmd_lower.replace("|", " ").replace(";", " ").replace("&&", " ").replace("||", " ").split()
            if pattern in tokens:
                logger.warning("sandbox_blocked_pattern", command=cmd, pattern=pattern)
                return False

    # Parse the command to get the base executable
    # Handle pipes: validate each command in the pipeline
    pipe_parts = cmd.split("|")
    for part in pipe_parts:
        part = part.strip()
        if not part:
            continue

        try:
            tokens = shlex.split(part)
        except ValueError:
            # Malformed command
            logger.warning("sandbox_parse_error", command=part)
            return False

        if not tokens:
            continue

        base_cmd = tokens[0].split("/")[-1]  # Handle full paths like /usr/bin/ls

        if base_cmd not in ALLOWED_COMMANDS:
            logger.warning("sandbox_blocked_command", command=cmd, base=base_cmd)
            return False

        # Validate subcommands for npm and git
        if base_cmd == "npm" and len(tokens) > 1:
            subcmd = tokens[1]
            if subcmd not in ALLOWED_NPM_SUBCOMMANDS:
                logger.warning("sandbox_blocked_npm", command=cmd, subcmd=subcmd)
                return False

        if base_cmd == "git" and len(tokens) > 1:
            subcmd = tokens[1]
            if subcmd not in ALLOWED_GIT_SUBCOMMANDS:
                logger.warning("sandbox_blocked_git", command=cmd, subcmd=subcmd)
                return False

    logger.info("sandbox_allowed", command=cmd[:80])
    return True
