"""Redis backend (ADR-0005): shared by every worker and process, survives restarts.

Works with any Redis 6+ including Upstash (`rediss://` URL). Only this file imports `redis`.

Atomicity is the whole point of using Lua here: two workers must never both read the same bucket
and both spend its last token. A Lua script runs as one indivisible step inside Redis, and it
reads the clock from Redis itself (`TIME`) so workers with skewed clocks still agree.
"""

import json
import math
from typing import Any

from redis.asyncio import Redis

from app.store.base import IdempotencyBegin, RateLimitResult

# KEYS[1] bucket hash {tokens, ts}; ARGV: capacity, refill tokens/second.
# Returns {allowed(0|1), remaining tokens (float as string), retry_after seconds}.
_TAKE_TOKEN = """
local t = redis.call('TIME')
local now = tonumber(t[1]) + tonumber(t[2]) / 1000000
local capacity = tonumber(ARGV[1])
local rate = tonumber(ARGV[2])

local bucket = redis.call('HMGET', KEYS[1], 'tokens', 'ts')
local tokens = tonumber(bucket[1])
local ts = tonumber(bucket[2])
if tokens == nil then
  tokens = capacity
  ts = now
end

tokens = math.min(capacity, tokens + math.max(0, now - ts) * rate)
local allowed = 0
local retry = 0
if tokens >= 1 - 1e-9 then
  allowed = 1
  tokens = math.max(0, tokens - 1)
else
  retry = math.max(1, math.ceil((1 - tokens) / rate))
end

redis.call('HSET', KEYS[1], 'tokens', tostring(tokens), 'ts', tostring(now))
redis.call('EXPIRE', KEYS[1], 3600)  -- idle buckets vanish after 1 h (architecture §5.1)
return {allowed, tostring(tokens), retry}
"""

# KEYS[1] record; ARGV: request_hash, in-progress ttl seconds.
# Returns {"new"} | {"in_progress"} | {"mismatch"} | {"replay", json}.
_BEGIN = """
local raw = redis.call('GET', KEYS[1])
if not raw then
  local fresh = cjson.encode({state='in_progress', request_hash=ARGV[1]})
  redis.call('SET', KEYS[1], fresh, 'EX', ARGV[2])
  return {'new'}
end
local rec = cjson.decode(raw)
if rec.request_hash ~= ARGV[1] then return {'mismatch'} end
if rec.state == 'in_progress' then return {'in_progress'} end
return {'replay', raw}
"""

IN_PROGRESS_TTL_SECONDS = 120


class RedisRateLimiter:
    def __init__(self, client: Redis, capacity: int, refill_per_minute: float, prefix: str = "rl"):
        self._take = client.register_script(_TAKE_TOKEN)
        self._capacity = capacity
        self._rate = refill_per_minute / 60
        self._prefix = prefix

    async def take(self, user_id: str) -> RateLimitResult:
        allowed, tokens, retry_after = await self._take(
            keys=[f"{self._prefix}:{user_id}"], args=[self._capacity, self._rate]
        )
        return RateLimitResult(
            allowed=bool(allowed),
            limit=self._capacity,
            remaining=math.floor(float(tokens) + 1e-9),
            retry_after=int(retry_after),
        )


class RedisResponseCache:
    def __init__(self, client: Redis, prefix: str = "cache"):
        self._client = client
        self._prefix = prefix

    async def get(self, key: str) -> dict[str, Any] | None:
        raw = await self._client.get(f"{self._prefix}:{key}")
        return json.loads(raw) if raw else None

    async def set(self, key: str, value: dict[str, Any], ttl_seconds: int) -> None:
        await self._client.set(f"{self._prefix}:{key}", json.dumps(value), ex=ttl_seconds)


class RedisIdempotencyStore:
    def __init__(self, client: Redis, prefix: str = "idem"):
        self._client = client
        self._begin = client.register_script(_BEGIN)
        self._prefix = prefix

    def _key(self, key: str) -> str:
        return f"{self._prefix}:{key}"

    async def begin(self, key: str, request_hash: str) -> IdempotencyBegin:
        outcome = await self._begin(
            keys=[self._key(key)], args=[request_hash, IN_PROGRESS_TTL_SECONDS]
        )
        kind = outcome[0].decode() if isinstance(outcome[0], bytes) else outcome[0]
        if kind == "replay":
            raw = outcome[1].decode() if isinstance(outcome[1], bytes) else outcome[1]
            return IdempotencyBegin("replay", json.loads(raw))
        return IdempotencyBegin(kind)  # type: ignore[arg-type]

    async def complete(self, key: str, record: dict[str, Any], ttl_seconds: int) -> None:
        redis_key = self._key(key)
        current = await self._client.get(redis_key)
        request_hash = json.loads(current)["request_hash"] if current else ""
        stored = {**record, "state": "completed", "request_hash": request_hash}
        await self._client.set(redis_key, json.dumps(stored), ex=ttl_seconds)

    async def abort(self, key: str) -> None:
        await self._client.delete(self._key(key))
