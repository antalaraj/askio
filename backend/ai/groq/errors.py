from groq import APIConnectionError, APIError, APITimeoutError, AuthenticationError, RateLimitError

from core.errors import AskioError


class MissingApiKeyError(Exception):
    """Raised when GROQ_API_KEY is missing."""


class GroqProviderError(AskioError):
    """Normalized Groq provider error suitable for JSON and SSE error envelopes."""


def is_quota_exhausted_message(message: str) -> bool:
    lower = (message or "").lower()
    return any(
        marker in lower
        for marker in ("quota", "tokens per day", "tpd", "requests per day", "rpd", "billing", "limit exceeded")
    )


def normalize_groq_exception(exc: Exception) -> GroqProviderError:
    """Convert Groq SDK exceptions into structured user-friendly Askio errors."""
    if isinstance(exc, MissingApiKeyError):
        return GroqProviderError(
            "Backend configuration error: GROQ_API_KEY is not set on the server. "
            "Please add your Groq API key to the backend environment variables.",
            status_code=500,
            code="groq_missing_api_key",
        )
    if isinstance(exc, AuthenticationError):
        return GroqProviderError(
            "Authentication failed: Invalid or missing Groq API key on server.",
            status_code=401,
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
