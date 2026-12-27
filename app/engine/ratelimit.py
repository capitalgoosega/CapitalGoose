"""
Sliding-window rate limiter.

With REDIS_URL set, counts are shared in Redis, so limits hold across several
app replicas. Without it, counts live in this process, which is only correct
while Railway runs ONE replica. If Redis is briefly unreachable we fall back to
the in-process count rather than refusing traffic.
"""
import logging
import os
import time
import uuid
from collections import defaultdict, deque

log = logging.getLogger(__name__)
_redis_client = None
_redis_checked = False


def _redis():
    global _redis_client, _redis_checked
    if not _redis_checked:
        _redis_checked = True
        url = os.environ.get("REDIS_URL", "").strip()
        if url:
            import redis
            _redis_client = redis.Redis.from_url(url, socket_timeout=0.5, socket_connect_timeout=0.5)
    return _redis_client


class SlidingWindowLimiter:
    def __init__(self, limit: int, window_seconds: float, clock=time.monotonic, name: str = None):
        self.limit = limit
        self.window = window_seconds
        self.clock = clock
        self.name = name or f"l{limit}w{int(window_seconds)}"
        self._hits = defaultdict(deque)

    def allow(self, key) -> bool:
        client = _redis() if self.clock is time.monotonic else None   # tests with a fake clock stay local
        if client is not None:
            try:
                return self._allow_redis(client, key)
            except Exception as e:   # Redis down: keep serving, limit locally
                log.warning("rate limiter: Redis unavailable (%s); using in-process counts", type(e).__name__)
        return self._allow_local(key)

    def _allow_local(self, key) -> bool:
        now = self.clock()
        hits = self._hits[key]
        while hits and now - hits[0] >= self.window:
            hits.popleft()
        if len(hits) >= self.limit:
            return False
        hits.append(now)
        return True

    def _allow_redis(self, client, key) -> bool:
        now = time.time()
        rkey = f"cg:rl:{self.name}:{key}"
        pipe = client.pipeline()
        pipe.zremrangebyscore(rkey, 0, now - self.window)
        pipe.zcard(rkey)
        _, count = pipe.execute()
        if count >= self.limit:
            return False
        pipe = client.pipeline()
        pipe.zadd(rkey, {f"{now}:{uuid.uuid4().hex[:8]}": now})
        pipe.expire(rkey, int(self.window) + 1)
        pipe.execute()
        return True

    # --- failure counting (wrong passwords, bad links): look without adding, add separately ---

    def count(self, key) -> int:
        client = _redis() if self.clock is time.monotonic else None
        if client is not None:
            try:
                now = time.time()
                return int(client.zcount(f"cg:rl:{self.name}:{key}", now - self.window, "+inf"))
            except Exception as e:
                log.warning("rate limiter: Redis unavailable (%s); using in-process counts", type(e).__name__)
        now = self.clock()
        hits = self._hits[key]
        while hits and now - hits[0] >= self.window:
            hits.popleft()
        return len(hits)

    def record(self, key) -> None:
        client = _redis() if self.clock is time.monotonic else None
        if client is not None:
            try:
                now = time.time()
                rkey = f"cg:rl:{self.name}:{key}"
                pipe = client.pipeline()
                pipe.zadd(rkey, {f"{now}:{uuid.uuid4().hex[:8]}": now})
                pipe.expire(rkey, int(self.window) + 1)
                pipe.execute()
                return
            except Exception as e:
                log.warning("rate limiter: Redis unavailable (%s); using in-process counts", type(e).__name__)
        self._hits[key].append(self.clock())
        if len(self._hits) > 50000:   # keep memory bounded if many addresses show up
            for k in list(self._hits)[:10000]:
                if not self._hits[k] or self.clock() - self._hits[k][-1] >= self.window:
                    self._hits.pop(k, None)

