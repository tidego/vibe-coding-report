"""Exponential-backoff retry decorator for async functions."""
from __future__ import annotations

import asyncio
import functools
import random
from typing import Optional, Tuple, Type

import httpx

from utils.logger import get_logger

logger = get_logger(__name__)

# Exceptions that are safe to retry by default.
DEFAULT_RETRYABLE: Tuple[Type[BaseException], ...] = (
    httpx.HTTPError,
    TimeoutError,
)


def async_retry(
    max_retries: int = 3,
    base_delay: float = 1.0,
    max_delay: float = 30.0,
    retryable_exceptions: Optional[Tuple[Type[BaseException], ...]] = None,
):
    """Decorator that retries an async function with exponential backoff + jitter.

    Args:
        max_retries: Total number of attempts (including the first call).
        base_delay: Initial delay in seconds before the first retry.
        max_delay: Upper bound on the computed delay.
        retryable_exceptions: Exception types that trigger a retry.
    """
    exceptions = retryable_exceptions or DEFAULT_RETRYABLE

    def decorator(fn):
        @functools.wraps(fn)
        async def wrapper(*args, **kwargs):
            last_exc: BaseException | None = None
            for attempt in range(1, max_retries + 1):
                try:
                    return await fn(*args, **kwargs)
                except exceptions as exc:
                    last_exc = exc
                    if attempt == max_retries:
                        logger.error(
                            "retry_exhausted",
                            function=fn.__qualname__,
                            attempt=attempt,
                            error=str(exc),
                        )
                        raise
                    delay = min(base_delay * (2 ** (attempt - 1)), max_delay)
                    delay += random.uniform(0, 0.3)
                    logger.warning(
                        "retrying",
                        function=fn.__qualname__,
                        attempt=attempt,
                        next_delay_s=round(delay, 3),
                        error=str(exc),
                    )
                    await asyncio.sleep(delay)
            # Should never reach here, but satisfy the type checker.
            raise last_exc  # type: ignore[misc]

        return wrapper

    return decorator
