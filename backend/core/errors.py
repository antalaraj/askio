from typing import Any


class AskioError(Exception):
    """Base structured error with HTTP status and machine-readable code."""

    def __init__(self, message: str, status_code: int = 500, code: str = "internal_error") -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code

    def to_dict(self, request_id: str | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "error": self.message,
            "code": self.code,
        }
        if request_id:
            payload["request_id"] = request_id
        return payload


class ValidationError(AskioError):
    def __init__(self, message: str) -> None:
        super().__init__(message, status_code=400, code="validation_error")


class AuthenticationRequiredError(AskioError):
    def __init__(self, message: str = "Authentication required.") -> None:
        super().__init__(message, status_code=401, code="auth_required")


class ForbiddenError(AskioError):
    def __init__(self, message: str = "Access denied.") -> None:
        super().__init__(message, status_code=403, code="forbidden")


class NotFoundError(AskioError):
    def __init__(self, message: str = "Resource not found.") -> None:
        super().__init__(message, status_code=404, code="not_found")


class RateLimitExceededError(AskioError):
    def __init__(self, message: str = "Too many requests. Please wait a moment before trying again.") -> None:
        super().__init__(message, status_code=429, code="rate_limit_exceeded")


class GroqConfigError(AskioError):
    def __init__(self, message: str) -> None:
        super().__init__(message, status_code=500, code="groq_config_error")
