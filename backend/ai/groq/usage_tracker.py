from dataclasses import dataclass, field
from threading import Lock


@dataclass
class GroqUsageTracker:
    """In-memory runtime tracker for Groq requests, token usage, and error categories."""

    requests_total: int = 0
    requests_succeeded: int = 0
    requests_failed: int = 0
    quota_exhausted_count: int = 0
    prompt_tokens_total: int = 0
    completion_tokens_total: int = 0
    _lock: Lock = field(default_factory=Lock, repr=False)

    def record_success(self, prompt_tokens: int = 0, completion_tokens: int = 0) -> None:
        with self._lock:
            self.requests_total += 1
            self.requests_succeeded += 1
            self.prompt_tokens_total += max(0, prompt_tokens)
            self.completion_tokens_total += max(0, completion_tokens)

    def record_failure(self, error_code: str = "error") -> None:
        with self._lock:
            self.requests_total += 1
            self.requests_failed += 1
            if error_code == "groq_quota_exhausted":
                self.quota_exhausted_count += 1

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            return {
                "requests_total": self.requests_total,
                "requests_succeeded": self.requests_succeeded,
                "requests_failed": self.requests_failed,
                "quota_exhausted_count": self.quota_exhausted_count,
                "prompt_tokens_total": self.prompt_tokens_total,
                "completion_tokens_total": self.completion_tokens_total,
            }


GLOBAL_USAGE_TRACKER = GroqUsageTracker()
