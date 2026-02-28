"""Async token-bucket rate limiter."""

import asyncio
import time


class TokenBucket:
    """Token bucket algorithm for rate limiting async operations.

    Args:
        rate: Tokens replenished per second.
        burst: Maximum tokens the bucket can hold.
    """

    def __init__(self, rate: float, burst: int):
        self.rate = rate
        self.burst = burst
        self.tokens = float(burst)
        self.last_refill = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self) -> float:
        """Acquire one token, sleeping if necessary.

        Returns:
            Wait time in milliseconds (0.0 if no wait was needed).
        """
        async with self._lock:
            now = time.monotonic()
            elapsed = now - self.last_refill
            self.tokens = min(self.burst, self.tokens + elapsed * self.rate)
            self.last_refill = now

            if self.tokens >= 1.0:
                self.tokens -= 1.0
                return 0.0

            wait_time = (1.0 - self.tokens) / self.rate
            self.tokens = 0.0
            self.last_refill = now + wait_time

        await asyncio.sleep(wait_time)
        return wait_time * 1000
