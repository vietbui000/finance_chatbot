"""Giới hạn tần suất lệnh theo người dùng (ARCHITECTURE §8.5: ~10 lệnh/phút/người).

Cửa sổ trượt trong RAM — đủ cho một tiến trình. Khi vượt giới hạn chỉ nhắc
một lần cho đến khi hết bị chặn, để spam không khiến bot spam lại.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable


class RateLimiter:
    def __init__(self, limit: int = 10, window: float = 60.0, clock: Callable[[], float] = time.monotonic) -> None:
        self.limit = limit
        self.window = window
        self._clock = clock
        self._hits: dict[int, deque[float]] = {}
        self._warned: set[int] = set()

    def allow(self, user_id: int) -> bool:
        now = self._clock()
        if len(self._hits) > 5000:
            self.cleanup()
        q = self._hits.setdefault(user_id, deque())
        while q and now - q[0] >= self.window:
            q.popleft()
        if len(q) >= self.limit:
            return False
        q.append(now)
        self._warned.discard(user_id)
        return True

    def should_warn(self, user_id: int) -> bool:
        """True ở lần bị chặn đầu tiên; sau đó im lặng cho tới khi được phép lại."""
        if user_id in self._warned:
            return False
        self._warned.add(user_id)
        return True

    def retry_after(self, user_id: int) -> float:
        q = self._hits.get(user_id)
        return max(0.0, self.window - (self._clock() - q[0])) if q else 0.0

    def cleanup(self) -> None:
        """Bỏ người dùng không còn lượt nào trong cửa sổ (gọi định kỳ để RAM không phình)."""
        now = self._clock()
        for uid in [u for u, q in self._hits.items() if not q or now - q[-1] >= self.window]:
            del self._hits[uid]
            self._warned.discard(uid)
