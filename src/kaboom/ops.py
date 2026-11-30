"""Stage 15: Operations & failure handling (structured logs, retries, timeouts)."""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from functools import wraps
from typing import Callable, TypeVar

from rich.logging import RichHandler

T = TypeVar("T")


def get_logger(name: str, level: str = "INFO") -> logging.Logger:
    """Return a structured logger with Rich formatting."""
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = RichHandler(rich_tracebacks=True, show_path=False)
        formatter = logging.Formatter("%(message)s", datefmt="[%X]")
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    return logger


class PipelineTimeoutError(TimeoutError):
    """Raised when a pipeline stage exceeds its configured timeout."""


def run_with_timeout(func: Callable[..., T], timeout_seconds: int, *args, **kwargs) -> T:
    """Execute a callable with a hard wall-clock timeout."""
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(func, *args, **kwargs)
        try:
            return future.result(timeout=timeout_seconds)
        except FuturesTimeoutError as exc:
            raise PipelineTimeoutError(
                f"Operation {func.__name__} timed out after {timeout_seconds}s"
            ) from exc


def retry_with_limit(max_retries: int = 2, backoff_seconds: float = 0.25):
    """Decorator that retries transient failures up to max_retries times."""

    def decorator(func: Callable[..., T]) -> Callable[..., T]:
        @wraps(func)
        def wrapper(*args, **kwargs) -> T:
            last_exc: Exception | None = None
            for attempt in range(max_retries + 1):
                try:
                    return func(*args, **kwargs)
                except Exception as exc:  # noqa: BLE001
                    last_exc = exc
                    if attempt < max_retries:
                        time.sleep(backoff_seconds * (attempt + 1))
            assert last_exc is not None
            raise last_exc

        return wrapper

    return decorator
