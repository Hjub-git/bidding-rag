-- 原子令牌桶限流脚本
-- KEYS[1] = 限流桶 Key（如 bidding:ratelimit:user:{id} 或 bidding:ratelimit:tender:{id}）
-- ARGV[1] = capacity（桶容量）
-- ARGV[2] = refill_rate_per_sec（每秒补充令牌数）
-- ARGV[3] = now_millis（当前毫秒时间戳）
-- ARGV[4] = requested_tokens（本次请求消耗令牌数）
-- ARGV[5] = ttl_seconds（键过期时间秒数）
-- 返回：{allowed (1/0), remaining_tokens (floor), retry_after_sec}

local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local refill_rate = tonumber(ARGV[2])
local now_millis = tonumber(ARGV[3])
local requested = tonumber(ARGV[4])
local ttl = tonumber(ARGV[5])

local data = redis.call('HMGET', key, 'tokens', 'last_refill_ms')
local tokens = tonumber(data[1])
local last_refill_ms = tonumber(data[2])

if tokens == nil or last_refill_ms == nil then
    tokens = capacity
    last_refill_ms = now_millis
else
    local elapsed_ms = math.max(0, now_millis - last_refill_ms)
    local refilled = (elapsed_ms / 1000.0) * refill_rate
    tokens = math.min(capacity, tokens + refilled)
    last_refill_ms = now_millis
end

if tokens >= requested then
    tokens = tokens - requested
    redis.call('HSET', key, 'tokens', tostring(tokens), 'last_refill_ms', tostring(last_refill_ms))
    if ttl ~= nil and ttl > 0 then
        redis.call('EXPIRE', key, ttl)
    end
    return {1, math.floor(tokens), 0}
else
    local deficit = requested - tokens
    local retry_after = 1
    if refill_rate ~= nil and refill_rate > 0 then
        retry_after = math.max(1, math.ceil(deficit / refill_rate))
    end
    redis.call('HSET', key, 'tokens', tostring(tokens), 'last_refill_ms', tostring(last_refill_ms))
    if ttl ~= nil and ttl > 0 then
        redis.call('EXPIRE', key, ttl)
    end
    return {0, math.floor(tokens), retry_after}
end
