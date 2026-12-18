local raw = redis.call('GET', KEYS[1])
if not raw then
  return 0
end
if string.find(raw, '"status": "pending"', 1, true) then
  return redis.call('DEL', KEYS[1])
end
return 0
