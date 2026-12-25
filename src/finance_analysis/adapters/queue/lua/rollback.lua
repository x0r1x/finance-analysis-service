local removed = 0
if ARGV[1] and ARGV[1] ~= '' then
  removed = redis.call('SREM', KEYS[3], ARGV[1])
end
if removed ~= 1 then
  return 0
end
if redis.call('GET', KEYS[4]) == ARGV[1] then
  redis.call('SET', KEYS[4], '0')
end
local n = redis.call('DECR', KEYS[1])
if n < 0 then
  redis.call('SET', KEYS[1], '0')
end
local opened = redis.call('DECR', KEYS[2])
if opened < 0 then
  redis.call('SET', KEYS[2], '0')
end
return n
