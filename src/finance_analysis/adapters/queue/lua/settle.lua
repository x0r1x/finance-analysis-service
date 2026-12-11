if ARGV[1] and ARGV[1] ~= '' then
  redis.call('SREM', KEYS[2], ARGV[1])
end
local opened = redis.call('DECR', KEYS[1])
if opened < 0 then
  redis.call('SET', KEYS[1], '0')
end
return opened
