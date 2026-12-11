local nxt = redis.call('LPOP', KEYS[2])
if nxt then
  redis.call('SET', KEYS[3], '1')
  return nxt
end
local n = redis.call('DECR', KEYS[1])
if n < 0 then
  redis.call('SET', KEYS[1], '0')
end
redis.call('SET', KEYS[3], '0')
return false
