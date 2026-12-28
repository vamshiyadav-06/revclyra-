"""Atomic check-and-reserve operations for the LLM resource manager.

Every operation exists twice with the same semantics:
- a Lua script, run by Redis as one atomic step, so two API workers or two backend instances can never
  reserve the same remaining capacity (this is the production path: REDIS_URL is required in production);
- a Python function run under the process-local store's lock (development without Redis, and the fallback
  while Redis is unreachable, where reservations are then only atomic within this process).

Data layout (all keys get the shared store's prefix in Redis):
- live sets are sorted sets whose member is "<id>|<owner>|<tokens>" and whose score is the expiry time
  (Unix seconds). Expired members are purged before every check, so a crashed worker's reservation frees
  itself when it expires;
- counters are plain integer strings with an expiry.
Nothing stored here is secret: ids, user ids, token counts and timestamps.

Every operation returns [reason, value]: reason "ok" or the limit that refused, value a number for the admin
view or the queue position.
"""

from typing import Dict, List, Sequence

# --------------------------------------------------------------------------------------------------------
# Lua (Redis)
# --------------------------------------------------------------------------------------------------------

_LUA_HELPERS = """
local function purge(key, now)
  redis.call('ZREMRANGEBYSCORE', key, '-inf', now)
end
local function owner_count(key, owner)
  local n = 0
  for _, member in ipairs(redis.call('ZRANGE', key, 0, -1)) do
    local first = string.find(member, '|', 1, true)
    if first then
      local second = string.find(member, '|', first + 1, true)
      local who = string.sub(member, first + 1, (second or 0) - 1)
      if who == owner then n = n + 1 end
    end
  end
  return n
end
local function token_sum(key)
  local total = 0
  for _, member in ipairs(redis.call('ZRANGE', key, 0, -1)) do
    local tokens = string.match(member, '|([%-%d]+)$')
    if tokens then total = total + tonumber(tokens) end
  end
  return total
end
local function num(key)
  return tonumber(redis.call('GET', key) or '0') or 0
end
"""

# KEYS: user live set, global live set, user day counter, user month counter
# ARGV: member prefix ("<id>|<owner>"), now, expiry, user_max_concurrent, global_max_concurrent, daily_limit,
#       monthly_limit, tokens wanted
# Refuses only when the budget is used up (spent + reserved by running answers); otherwise reserves the wanted
# tokens, at most the room that is left, and returns the amount reserved (the stored member ends with it).
LUA_USER_ADMIT = _LUA_HELPERS + """
local now = tonumber(ARGV[2])
purge(KEYS[1], now)
purge(KEYS[2], now)
local user_max, global_max = tonumber(ARGV[4]), tonumber(ARGV[5])
local daily, monthly, tokens = tonumber(ARGV[6]), tonumber(ARGV[7]), tonumber(ARGV[8])
local active = redis.call('ZCARD', KEYS[1])
if user_max > 0 and active >= user_max then return {'user_concurrency', active} end
local everyone = redis.call('ZCARD', KEYS[2])
if global_max > 0 and everyone >= global_max then return {'global_concurrency', everyone} end
local reserved = token_sum(KEYS[1])
if daily > 0 then
  local room = daily - num(KEYS[3]) - reserved
  if room <= 0 then return {'user_daily_tokens', daily - room} end
  if room < tokens then tokens = room end
end
if monthly > 0 then
  local room = monthly - num(KEYS[4]) - reserved
  if room <= 0 then return {'user_monthly_tokens', monthly - room} end
  if room < tokens then tokens = room end
end
if daily <= 0 and monthly <= 0 then tokens = 0 end
local member = ARGV[1] .. '|' .. tokens
redis.call('ZADD', KEYS[1], tonumber(ARGV[3]), member)
redis.call('ZADD', KEYS[2], tonumber(ARGV[3]), member)
redis.call('PEXPIRE', KEYS[1], 86400000)
redis.call('PEXPIRE', KEYS[2], 86400000)
return {'ok', tokens}
"""

# KEYS: provider live set, group minute requests, group minute tokens, group day tokens
#       [, key live set, key minute requests, key minute tokens, key day tokens]
# ARGV: member, owner, now, expiry, provider_max_concurrent, owner_max, rpm, tpm, daily, tokens
#       [, key max_concurrent, key rpm, key tpm, key daily]
# The optional key part (the API key's own counters and limits; 0 = no limit) is checked after the provider's
# and counted in the same script, so every worker sees one consistent count per key.
LUA_CALL_ACQUIRE = _LUA_HELPERS + """
local now = tonumber(ARGV[3])
purge(KEYS[1], now)
local provider_max, owner_max = tonumber(ARGV[5]), tonumber(ARGV[6])
local rpm, tpm, daily, tokens = tonumber(ARGV[7]), tonumber(ARGV[8]), tonumber(ARGV[9]), tonumber(ARGV[10])
local active = redis.call('ZCARD', KEYS[1])
if provider_max > 0 and active >= provider_max then return {'provider_concurrency', active} end
if owner_max > 0 and owner_count(KEYS[1], ARGV[2]) >= owner_max then return {'fair_share', active} end
local requests = num(KEYS[2])
if rpm > 0 and requests + 1 > rpm then return {'requests_per_minute', requests} end
local minute_tokens = num(KEYS[3])
if tpm > 0 and minute_tokens + tokens > tpm then return {'tokens_per_minute', minute_tokens} end
local day_tokens = num(KEYS[4])
if daily > 0 and day_tokens + tokens > daily then return {'daily_tokens', day_tokens} end
local per_key = #KEYS >= 8
if per_key then
  purge(KEYS[5], now)
  local key_max, key_rpm, key_tpm, key_daily = tonumber(ARGV[11]), tonumber(ARGV[12]), tonumber(ARGV[13]), tonumber(ARGV[14])
  local key_active = redis.call('ZCARD', KEYS[5])
  if key_max > 0 and key_active >= key_max then return {'key_concurrency', key_active} end
  local key_requests = num(KEYS[6])
  if key_rpm > 0 and key_requests + 1 > key_rpm then return {'key_requests_per_minute', key_requests} end
  local key_minute = num(KEYS[7])
  if key_tpm > 0 and key_minute + tokens > key_tpm then return {'key_tokens_per_minute', key_minute} end
  local key_day = num(KEYS[8])
  if key_daily > 0 and key_day + tokens > key_daily then return {'key_daily_tokens', key_day} end
  redis.call('INCRBY', KEYS[6], 1)
  redis.call('INCRBY', KEYS[7], tokens)
  redis.call('INCRBY', KEYS[8], tokens)
  redis.call('PEXPIRE', KEYS[6], 120000)
  redis.call('PEXPIRE', KEYS[7], 120000)
  redis.call('PEXPIRE', KEYS[8], 172800000)
  redis.call('ZADD', KEYS[5], tonumber(ARGV[4]), ARGV[1])
  redis.call('PEXPIRE', KEYS[5], 86400000)
end
redis.call('INCRBY', KEYS[2], 1)
redis.call('INCRBY', KEYS[3], tokens)
redis.call('INCRBY', KEYS[4], tokens)
redis.call('PEXPIRE', KEYS[2], 120000)
redis.call('PEXPIRE', KEYS[3], 120000)
redis.call('PEXPIRE', KEYS[4], 172800000)
redis.call('ZADD', KEYS[1], tonumber(ARGV[4]), ARGV[1])
redis.call('PEXPIRE', KEYS[1], 86400000)
return {'ok', active + 1}
"""

# KEYS: provider live set, group minute tokens, group day tokens [, key live set, key minute tokens,
# key day tokens].  ARGV: member, token correction
LUA_CALL_RELEASE = """
local removed = redis.call('ZREM', KEYS[1], ARGV[1])
local delta = tonumber(ARGV[2])
if removed == 1 and delta ~= 0 then
  if redis.call('EXISTS', KEYS[2]) == 1 then redis.call('INCRBY', KEYS[2], delta) end
  if redis.call('EXISTS', KEYS[3]) == 1 then redis.call('INCRBY', KEYS[3], delta) end
end
if #KEYS >= 6 then
  local key_removed = redis.call('ZREM', KEYS[4], ARGV[1])
  if key_removed == 1 and delta ~= 0 then
    if redis.call('EXISTS', KEYS[5]) == 1 then redis.call('INCRBY', KEYS[5], delta) end
    if redis.call('EXISTS', KEYS[6]) == 1 then redis.call('INCRBY', KEYS[6], delta) end
  end
end
return {'ok', removed}
"""

# KEYS: any number of live sets.  ARGV: member.  Removes the member from each.
LUA_RELEASE_MEMBER = """
local removed = 0
for _, key in ipairs(KEYS) do removed = removed + redis.call('ZREM', key, ARGV[1]) end
return {'ok', removed}
"""

# KEYS: queue (score = order), queue expiry set.
# ARGV: member, owner, now, expiry, owner_max, total_max, fairness_seconds, priority_boost_seconds
# Order = now + (answers this owner already has waiting) x fairness - boost: one user's burst goes behind others.
LUA_QUEUE_JOIN = _LUA_HELPERS + """
local function sync_queue(q, e, now)
  local expired = redis.call('ZRANGEBYSCORE', e, '-inf', now)
  for _, member in ipairs(expired) do redis.call('ZREM', q, member) end
  redis.call('ZREMRANGEBYSCORE', e, '-inf', now)
  -- An entry whose expiry was purged elsewhere (e.g. by live_members) must not stay in the order. Only scanned
  -- when the sets disagree, so a poll stays O(log n) under load.
  if redis.call('ZCARD', q) > redis.call('ZCARD', e) then
    for _, member in ipairs(redis.call('ZRANGE', q, 0, -1)) do
      if redis.call('ZSCORE', e, member) == false then redis.call('ZREM', q, member) end
    end
  end
end
local now = tonumber(ARGV[3])
sync_queue(KEYS[1], KEYS[2], now)
local owner_max, total_max = tonumber(ARGV[5]), tonumber(ARGV[6])
local mine = owner_count(KEYS[1], ARGV[2])
if owner_max > 0 and mine >= owner_max then return {'user_queue_full', mine} end
local size = redis.call('ZCARD', KEYS[1])
if total_max > 0 and size >= total_max then return {'queue_full', size} end
redis.call('ZADD', KEYS[1], now + mine * tonumber(ARGV[7]) - tonumber(ARGV[8]), ARGV[1])
redis.call('ZADD', KEYS[2], tonumber(ARGV[4]), ARGV[1])
redis.call('PEXPIRE', KEYS[1], 86400000)
redis.call('PEXPIRE', KEYS[2], 86400000)
return {'ok', redis.call('ZRANK', KEYS[1], ARGV[1])}
"""

# KEYS: queue, queue expiry set.  ARGV: member, now.  value = rank (0 = first), -1 when not queued.
LUA_QUEUE_RANK = """
local function sync_queue(q, e, now)
  local expired = redis.call('ZRANGEBYSCORE', e, '-inf', now)
  for _, member in ipairs(expired) do redis.call('ZREM', q, member) end
  redis.call('ZREMRANGEBYSCORE', e, '-inf', now)
  -- An entry whose expiry was purged elsewhere (e.g. by live_members) must not stay in the order. Only scanned
  -- when the sets disagree, so a poll stays O(log n) under load.
  if redis.call('ZCARD', q) > redis.call('ZCARD', e) then
    for _, member in ipairs(redis.call('ZRANGE', q, 0, -1)) do
      if redis.call('ZSCORE', e, member) == false then redis.call('ZREM', q, member) end
    end
  end
end
sync_queue(KEYS[1], KEYS[2], tonumber(ARGV[2]))
local rank = redis.call('ZRANK', KEYS[1], ARGV[1])
if rank == false then return {'missing', -1} end
return {'ok', rank}
"""

# KEYS: one live set.  ARGV: now.  Purges expired members and returns them (for the admin view).
LUA_LIVE_MEMBERS = """
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', tonumber(ARGV[1]))
return redis.call('ZRANGE', KEYS[1], 0, -1)
"""

# KEYS: queue, queue expiry set, ticket hash.  ARGV: member, lease_until, now.
# Renews a waiting ticket's lease (its expiry score) and heartbeat while it is still queued and not claimed;
# a ticket whose worker stopped renewing drops out of the order by itself when the lease runs out.
LUA_QUEUE_TOUCH = """
if redis.call('ZSCORE', KEYS[1], ARGV[1]) == false then return {'missing', 0} end
if redis.call('HEXISTS', KEYS[3], 'claim') == 1 then return {'claimed', 0} end
redis.call('ZADD', KEYS[2], 'XX', tonumber(ARGV[2]), ARGV[1])
redis.call('HSET', KEYS[3], 'heartbeat_at', ARGV[3])
return {'ok', 1}
"""

# KEYS: a live set.  ARGV: member, expiry, now.  Adds/renews the member, purges expired ones, returns the count.
LUA_HEARTBEAT = """
redis.call('ZADD', KEYS[1], tonumber(ARGV[2]), ARGV[1])
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', tonumber(ARGV[3]))
redis.call('PEXPIRE', KEYS[1], 86400000)
return {'ok', redis.call('ZCARD', KEYS[1])}
"""

LUA: Dict[str, str] = {
    "heartbeat": LUA_HEARTBEAT,
    "queue_touch": LUA_QUEUE_TOUCH,
    "user_admit": LUA_USER_ADMIT,
    "call_acquire": LUA_CALL_ACQUIRE,
    "call_release": LUA_CALL_RELEASE,
    "release_member": LUA_RELEASE_MEMBER,
    "queue_join": LUA_QUEUE_JOIN,
    "queue_rank": LUA_QUEUE_RANK,
    "live_members": LUA_LIVE_MEMBERS,
}


# --------------------------------------------------------------------------------------------------------
# Python (process-local store; called with the store's lock held)
# --------------------------------------------------------------------------------------------------------

def _zset(store, key: str) -> Dict[str, float]:
    if not store._alive(key) or not isinstance(store._values[key], dict) or store._values[key].get("__zset__") is None:
        store._values[key] = {"__zset__": 0.0}
        store._expiry.pop(key, None)
    return store._values[key]


def _members(zset: Dict[str, float]) -> List[str]:
    return sorted((m for m in zset if m != "__zset__"), key=lambda m: (zset[m], m))


def _purge(zset: Dict[str, float], now: float) -> None:
    for member in [m for m in zset if m != "__zset__" and zset[m] <= now]:
        del zset[member]


def _owner(member: str) -> str:
    parts = member.split("|")
    return parts[1] if len(parts) > 1 else ""


def _owner_count(zset: Dict[str, float], owner: str) -> int:
    return sum(1 for m in _members(zset) if _owner(m) == owner)


def _token_sum(zset: Dict[str, float]) -> int:
    total = 0
    for member in _members(zset):
        try:
            total += int(member.rsplit("|", 1)[1])
        except (IndexError, ValueError):
            continue
    return total


def _num(store, key: str) -> int:
    value = store._values.get(key) if store._alive(key) else None
    try:
        return int(float(value)) if isinstance(value, str) else 0
    except ValueError:
        return 0


def _incr(store, key: str, amount: int, ttl: float) -> None:
    store._values[key] = str(_num(store, key) + int(amount))
    store._expiry[key] = store._clock() + ttl


def _py_user_admit(store, keys: Sequence[str], args: Sequence) -> list:
    prefix, now, expiry = str(args[0]), float(args[1]), float(args[2])
    user_max, global_max, daily, monthly, tokens = (int(float(a)) for a in args[3:8])
    mine, everyone = _zset(store, keys[0]), _zset(store, keys[1])
    _purge(mine, now)
    _purge(everyone, now)
    active = len(_members(mine))
    if user_max > 0 and active >= user_max:
        return ["user_concurrency", active]
    if global_max > 0 and len(_members(everyone)) >= global_max:
        return ["global_concurrency", len(_members(everyone))]
    reserved = _token_sum(mine)
    for limit, key, reason in ((daily, keys[2], "user_daily_tokens"), (monthly, keys[3], "user_monthly_tokens")):
        if limit > 0:
            room = limit - _num(store, key) - reserved
            if room <= 0:
                return [reason, limit - room]
            tokens = min(tokens, room)
    if daily <= 0 and monthly <= 0:
        tokens = 0
    member = f"{prefix}|{tokens}"
    mine[member] = expiry
    everyone[member] = expiry
    return ["ok", tokens]


def _py_call_acquire(store, keys: Sequence[str], args: Sequence) -> list:
    member, owner, now, expiry = str(args[0]), str(args[1]), float(args[2]), float(args[3])
    provider_max, owner_max, rpm, tpm, daily, tokens = (int(float(a)) for a in args[4:10])
    live = _zset(store, keys[0])
    _purge(live, now)
    active = len(_members(live))
    if provider_max > 0 and active >= provider_max:
        return ["provider_concurrency", active]
    if owner_max > 0 and _owner_count(live, owner) >= owner_max:
        return ["fair_share", active]
    requests = _num(store, keys[1])
    if rpm > 0 and requests + 1 > rpm:
        return ["requests_per_minute", requests]
    minute_tokens = _num(store, keys[2])
    if tpm > 0 and minute_tokens + tokens > tpm:
        return ["tokens_per_minute", minute_tokens]
    day_tokens = _num(store, keys[3])
    if daily > 0 and day_tokens + tokens > daily:
        return ["daily_tokens", day_tokens]
    if len(keys) >= 8:
        key_max, key_rpm, key_tpm, key_daily = (int(float(a)) for a in args[10:14])
        key_live = _zset(store, keys[4])
        _purge(key_live, now)
        key_active = len(_members(key_live))
        if key_max > 0 and key_active >= key_max:
            return ["key_concurrency", key_active]
        key_requests = _num(store, keys[5])
        if key_rpm > 0 and key_requests + 1 > key_rpm:
            return ["key_requests_per_minute", key_requests]
        key_minute = _num(store, keys[6])
        if key_tpm > 0 and key_minute + tokens > key_tpm:
            return ["key_tokens_per_minute", key_minute]
        key_day = _num(store, keys[7])
        if key_daily > 0 and key_day + tokens > key_daily:
            return ["key_daily_tokens", key_day]
        _incr(store, keys[5], 1, 120)
        _incr(store, keys[6], tokens, 120)
        _incr(store, keys[7], tokens, 172800)
        key_live[member] = expiry
    _incr(store, keys[1], 1, 120)
    _incr(store, keys[2], tokens, 120)
    _incr(store, keys[3], tokens, 172800)
    live[member] = expiry
    return ["ok", active + 1]


def _py_call_release(store, keys: Sequence[str], args: Sequence) -> list:
    member, delta = str(args[0]), int(float(args[1]))
    live = _zset(store, keys[0])
    removed = 1 if live.pop(member, None) is not None else 0
    if removed and delta:
        for key in keys[1:3]:
            if store._alive(key):
                store._values[key] = str(_num(store, key) + delta)
    if len(keys) >= 6 and _zset(store, keys[3]).pop(member, None) is not None and delta:
        for key in keys[4:6]:
            if store._alive(key):
                store._values[key] = str(_num(store, key) + delta)
    return ["ok", removed]


def _py_release_member(store, keys: Sequence[str], args: Sequence) -> list:
    removed = 0
    for key in keys:
        removed += 1 if _zset(store, key).pop(str(args[0]), None) is not None else 0
    return ["ok", removed]


def _queue_purge(store, keys: Sequence[str], now: float) -> None:
    queue, expiry = _zset(store, keys[0]), _zset(store, keys[1])
    for member in [m for m in _members(expiry) if expiry[m] <= now]:
        queue.pop(member, None)
        del expiry[member]
    for member in [m for m in _members(queue) if m not in expiry]:
        del queue[member]


def _py_queue_join(store, keys: Sequence[str], args: Sequence) -> list:
    member, owner, now, expires_at = str(args[0]), str(args[1]), float(args[2]), float(args[3])
    owner_max, total_max = int(float(args[4])), int(float(args[5]))
    fairness, boost = float(args[6]), float(args[7])
    _queue_purge(store, keys, now)
    queue = _zset(store, keys[0])
    mine = _owner_count(queue, owner)
    if owner_max > 0 and mine >= owner_max:
        return ["user_queue_full", mine]
    size = len(_members(queue))
    if total_max > 0 and size >= total_max:
        return ["queue_full", size]
    queue[member] = now + mine * fairness - boost
    _zset(store, keys[1])[member] = expires_at
    return ["ok", _members(queue).index(member)]


def _py_queue_rank(store, keys: Sequence[str], args: Sequence) -> list:
    _queue_purge(store, keys, float(args[1]))
    members = _members(_zset(store, keys[0]))
    member = str(args[0])
    return ["ok", members.index(member)] if member in members else ["missing", -1]


def _py_live_members(store, keys: Sequence[str], args: Sequence) -> list:
    live = _zset(store, keys[0])
    _purge(live, float(args[0]))
    return _members(live)


def _py_queue_touch(store, keys: Sequence[str], args: Sequence) -> list:
    member = str(args[0])
    queue, expiry = _zset(store, keys[0]), _zset(store, keys[1])
    if member not in queue:
        return ["missing", 0]
    ticket = store._hash(keys[2])
    if "claim" in ticket:
        return ["claimed", 0]
    if member in expiry:
        expiry[member] = float(args[1])
    ticket["heartbeat_at"] = str(args[2])
    return ["ok", 1]


def _py_heartbeat(store, keys: Sequence[str], args: Sequence) -> list:
    live = _zset(store, keys[0])
    live[str(args[0])] = float(args[1])
    _purge(live, float(args[2]))
    return ["ok", len(_members(live))]


PY = {
    "heartbeat": _py_heartbeat,
    "queue_touch": _py_queue_touch,
    "user_admit": _py_user_admit,
    "call_acquire": _py_call_acquire,
    "call_release": _py_call_release,
    "release_member": _py_release_member,
    "queue_join": _py_queue_join,
    "queue_rank": _py_queue_rank,
    "live_members": _py_live_members,
}
