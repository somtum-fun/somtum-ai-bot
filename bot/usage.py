from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from typing import Any


class UsageTracker:
    """Persists request & token usage counts (all-time, daily, and per provider/model)."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.data: dict[str, Any] = self._load()

    def _load(self) -> dict[str, Any]:
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                d = json.load(f)
                if isinstance(d, dict):
                    d.setdefault("totals", {"requests": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0})
                    d.setdefault("daily", {})
                    d.setdefault("by_model", {})
                    return d
        except Exception:
            pass
        return {
            "totals": {"requests": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            "daily": {},
            "by_model": {},
        }

    def _save(self) -> None:
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        tmp = f"{self.path}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, indent=2)
        os.replace(tmp, self.path)

    def record(self, provider: str, model: str, prompt_tokens: int, completion_tokens: int, total_tokens: int) -> None:
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        key = f"{provider}/{model}"
        for bucket in (
            self.data["totals"],
            self.data["daily"].setdefault(day, {"requests": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}),
            self.data["by_model"].setdefault(key, {"requests": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}),
        ):
            bucket["requests"] += 1
            bucket["prompt_tokens"] += max(0, int(prompt_tokens))
            bucket["completion_tokens"] += max(0, int(completion_tokens))
            bucket["total_tokens"] += max(0, int(total_tokens))
        # Keep last 60 days of daily buckets
        if len(self.data["daily"]) > 60:
            for old in sorted(self.data["daily"].keys())[:-60]:
                del self.data["daily"][old]
        try:
            self._save()
        except Exception:
            pass

    def summary(self) -> dict[str, Any]:
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        return {
            "today_key": day,
            "today": self.data["daily"].get(day, {"requests": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}),
            "totals": self.data["totals"],
            "by_model": self.data["by_model"],
        }
