local op = tostring(ARGV[1])
local own = redis.call('GET', KEYS[1])
if own and tostring(own) == op then
  redis.call('DEL', KEYS[1])
end
if ARGV[2] == '1' then
  local held = redis.call('GET', KEYS[3])
  if held and tostring(held) == op then
    redis.call('SET', KEYS[3], '0')
  end
  return 1
end
local claim = redis.call('GET', KEYS[2])
if claim and tostring(claim) == op then
  redis.call('DEL', KEYS[2])
end
return 1
