if not ARGV[1] or ARGV[1] == '' then
  return 0
end
local removed = redis.call('SREM', KEYS[2], ARGV[1])
if removed ~= 1 then
  return 0
end
local opened = redis.call('DECR', KEYS[1])
if opened < 0 then
  redis.call('SET', KEYS[1], '0')
end
return opened
