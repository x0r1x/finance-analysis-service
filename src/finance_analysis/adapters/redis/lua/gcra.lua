local now = tonumber(ARGV[1])
local interval = tonumber(ARGV[2])
local burst = tonumber(ARGV[3])
local cost = tonumber(ARGV[4])
local tat = redis.call('GET', KEYS[1])
if not tat then
  tat = now
else
  tat = tonumber(tat)
end
local new_tat = math.max(now, tat) + (interval * cost)
local allow_at = new_tat - (burst * interval)
if allow_at > now then
  return {0, math.ceil((allow_at - now) / 1000)}
end
local ttl = math.ceil(burst * interval + interval)
redis.call('SET', KEYS[1], tostring(new_tat), 'PX', ttl)
return {1, 0}
