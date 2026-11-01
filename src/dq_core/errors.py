from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


def _safe_detail(value: Any, depth: int = 0) -> Any:
    if depth > 4:
        return "<truncated>"
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if value == value and abs(value) != float("inf") else str(value)
    if isinstance(value, str):
        from .util import safe_text

        return safe_text(value, limit=240)
    if isinstance(value, dict):
        from .util import safe_text

        return {
            safe_text(str(key), limit=80): _safe_detail(child, depth + 1)
            for key, child in list(value.items())[:50]
        }
    if isinstance(value, (list, tuple)):
        return [_safe_detail(child, depth + 1) for child in list(value)[:50]]
    return f"<{type(value).__name__}>"


@dataclass
class DQError(Exception):
    code: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)

    def __str__(self) -> str:
        return f"{self.code}: {self.message}"

    def payload(self) -> dict[str, Any]:
        """The bare error object, without the legacy {"ok": False} wrapper."""
        from .util import safe_text

        return {
            "code": self.code,
            "message": safe_text(self.message, limit=500),
            "details": _safe_detail(self.details),
        }

    def to_dict(self) -> dict[str, Any]:
        return {"ok": False, "error": self.payload()}


def fail(code: str, message: str, **details: Any) -> None:
    raise DQError(code=code, message=message, details=details)
