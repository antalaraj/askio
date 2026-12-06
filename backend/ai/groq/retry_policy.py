import logging
import time
from collections.abc import Callable
from typing import TypeVar

from groq import (
    APIConnectionError,
    APIError,
    APITimeoutError,
    AuthenticationError,
    PermissionDeniedError,
    RateLimitError,
)

from ai.groq.errors import is_auth_error, is_quota_exhausted_message

logger = logging.getLogger(__name__)
T = TypeVar("T")


def is_retryable_groq_error(exc: Exception) -> bool:
    """
    Retry ONLY transient network/timeout/5xx provider errors on the active credential.
    NEVER retry auth failures (401/403), validation errors, or quota-exhausted responses.
    """
    if is_auth_error(exc) or isinstance(exc, (AuthenticationError, PermissionDeniedError)):
        return False
    if isinstance(exc, RateLimitError):
        # Never retry daily quota/TPD/RPD exhaustion; only short burst RPM may retry once if needed
        return not is_quota_exhausted_message(str(exc))
    if isinstance(exc, (APIConnectionError, APITimeoutError)):
        return True
    if isinstance(exc, APIError):
        status = getattr(exc, "status_code", None)
        return status is not None and status >= 500
    return False


def is_failover_eligible_error(exc: Exception) -> bool:
    """
    Determine whether an authorized backup Groq credential should be tried for the request.
    Covers HTTP 429 (rate-limit or quota exhausted), HTTP 5xx, and connection/timeout failures.
    Never fails over on 401/403 authentication errors or 400/404/422 client request errors.
    """
    if is_auth_error(exc):
        return False
    if isinstance(exc, (RateLimitError, APIConnectionError, APITimeoutError)):
        return True
    if isinstance(exc, APIError):
        status = getattr(exc, "status_code", None)
        return status == 429 or (status is not None and status >= 500)
    return False


def call_with_bounded_retry(
    fn: Callable[[], T],
    max_retries: int = 2,
    base_delay_s: float = 0.4,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> T:
    """Execute Groq SDK operation with bounded exponential backoff on transient failures."""
    attempt = 0
    while True:
        try:
            return fn()
        except Exception as exc:
            if attempt >= max_retries or not is_retryable_groq_error(exc):
                raise
            # Quota-exhausted RateLimitErrors are caught above; transient RPM gets capped single retry
            if isinstance(exc, RateLimitError) and attempt >= 1:
                raise
            delay = base_delay_s * (2**attempt)
            logger.warning(
                "Transient Groq failure (%s); retrying attempt %d/%d in %.2fs",
                type(exc).__name__,
                attempt + 1,
                max_retries,
                delay,
            )
            sleep_fn(delay)
            attempt += 1
