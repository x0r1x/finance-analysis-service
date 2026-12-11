local opened = redis.call('DECR', KEYS[1])
if opened < 0 then
  redis.call('SET', KEYS[1], '0')
end
return opened
