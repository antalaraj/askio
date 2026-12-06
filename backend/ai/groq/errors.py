from groq import (
    APIConnectionError,
    APIError,
    APITimeoutError,
    AuthenticationError,
    PermissionDeniedError,
    RateLimitError,
)

from core.errors import AskioError


class MissingApiKeyError(Exception):
    """Raised when GROQ_API_KEY is missing."""


class AllGroqKeysExhaustedError(Exception):
    """Raised when all configured Groq credentials failed with rate-limit, quota, or transient 5xx errors."""

    def __init__(
        self,
        last_error: Exception | None,
        attempted_count: int,
        had_rate_limit: bool = False,
        had_quota_exhausted: bool = False,
    ) -> None:
        self.last_error = last_error
        self.attempted_count = max(1, attempted_count)
        self.had_rate_limit = had_rate_limit
        self.had_quota_exhausted = had_quota_exhausted
        super().__init__(str(last_error) if last_error else "All configured Groq API keys are unavailable.")


class GroqProviderError(AskioError):
    """Normalized Groq provider error suitable for JSON and SSE error envelopes."""


def is_auth_error(exc: Exception) -> bool:
    """Return True for HTTP 401/403 authentication or authorization failures."""
    if isinstance(exc, (AuthenticationError, PermissionDeniedError)):
        return True
    if isinstance(exc, APIError):
        return getattr(exc, "status_code", None) in (401, 403)
    return False


def is_quota_exhausted_message(message: str) -> bool:
    lower = (message or "").lower()
    return any(
        marker in lower
        for marker in ("quota", "tokens per day", "tpd", "requests per day", "rpd", "billing", "limit exceeded")
    )


def normalize_groq_exception(exc: Exception) -> GroqProviderError:
    """Convert Groq SDK exceptions into structured user-friendly Askio errors."""
    if isinstance(exc, AllGroqKeysExhaustedError):
        if exc.attempted_count == 1 and exc.last_error is not None:
            return normalize_groq_exception(exc.last_error)
        if exc.had_quota_exhausted:
            return GroqProviderError(
                f"All {exc.attempted_count} configured Groq API keys have reached their quota or rate limit. "
                "Please wait until quota resets or try again later.",
                status_code=429,
                code="groq_quota_exhausted",
            )
        if exc.had_rate_limit:
            return GroqProviderError(
                f"All {exc.attempted_count} configured Groq API keys are currently rate-limited. "
                "Please wait a few seconds and try again.",
                status_code=429,
                code="groq_rate_limited",
            )
        if isinstance(exc.last_error, APITimeoutError):
            return GroqProviderError(
                f"Requests timed out across all {exc.attempted_count} configured Groq credentials. "
                "Please wait a moment and try again.",
                status_code=504,
                code="groq_timeout",
            )
        if isinstance(exc.last_error, APIConnectionError):
            return GroqProviderError(
                f"Unable to connect to Groq across all {exc.attempted_count} configured credentials. "
                "Please check connectivity and retry shortly.",
                status_code=503,
                code="groq_connection_error",
            )
        return GroqProviderError(
            f"Groq service is temporarily unavailable across all {exc.attempted_count} configured credentials. "
            "Please wait a few seconds and try again.",
            status_code=503,
            code="groq_service_unavailable",
        )
    if isinstance(exc, MissingApiKeyError):
        return GroqProviderError(
            "Backend configuration error: GROQ_API_KEY is not set on the server. "
            "Please add your Groq API key to the backend environment variables.",
            status_code=500,
            code="groq_missing_api_key",
        )
    if isinstance(exc, AuthenticationError) or (isinstance(exc, APIError) and getattr(exc, "status_code", None) == 401):
        return GroqProviderError(
            "Authentication failed: Invalid or missing Groq API key on server.",
            status_code=401,
            code="groq_auth_failed",
        )
    if isinstance(exc, PermissionDeniedError) or (isinstance(exc, APIError) and getattr(exc, "status_code", None) == 403):
        return GroqProviderError(
            "Authorization failed: Configured Groq API key lacks permission for this request.",
            status_code=403,
            code="groq_auth_failed",
        )
    if isinstance(exc, RateLimitError):
        if is_quota_exhausted_message(str(exc)):
            return GroqProviderError(
                "Groq free-tier daily quota or token limit reached. Please wait until quota resets or retry later.",
                status_code=429,
                code="groq_quota_exhausted",
            )
        return GroqProviderError(
            "Groq API rate limit exceeded. Please wait a few seconds and try again.",
            status_code=429,
            code="groq_rate_limited",
        )
    if isinstance(exc, APITimeoutError):
        return GroqProviderError(
            "The response is taking longer than expected. Please try again.",
            status_code=504,
            code="groq_timeout",
        )
    if isinstance(exc, APIConnectionError):
        return GroqProviderError(
            "Unable to connect to AI provider. Please check your internet connection.",
            status_code=503,
            code="groq_connection_error",
        )
    if isinstance(exc, APIError):
        return GroqProviderError(
            "Sorry, something went wrong while generating your response.",
            status_code=502,
            code="groq_api_error",
        )
    return GroqProviderError(
        "An internal server error occurred. Please try again later.",
        status_code=500,
        code="internal_error",
    )
