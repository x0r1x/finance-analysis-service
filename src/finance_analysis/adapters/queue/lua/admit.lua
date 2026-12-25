local n = redis.call('INCR', KEYS[1])
if n > tonumber(ARGV[1]) then
  redis.call('DECR', KEYS[1])
  return -1
end
redis.call('INCR', KEYS[2])
if ARGV[2] and ARGV[2] ~= '' then
  redis.call('SADD', KEYS[3], ARGV[2])
  if n == 1 then
    redis.call('SET', KEYS[4], ARGV[2])
  end
end
return n
