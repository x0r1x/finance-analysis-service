local n = redis.call('DECR', KEYS[1])
if n < 0 then
  redis.call('SET', KEYS[1], '0')
end
local opened = redis.call('DECR', KEYS[2])
if opened < 0 then
  redis.call('SET', KEYS[2], '0')
end
return n
