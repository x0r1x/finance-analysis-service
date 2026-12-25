-- Каждый элемент wait уже учтён при admit. Завершение снимает ровно один допуск.
local n = redis.call('DECR', KEYS[1])
if n < 0 then
  redis.call('SET', KEYS[1], '0')
end
local nxt = redis.call('LPOP', KEYS[2])
if nxt then
  local decoded, body = pcall(cjson.decode, nxt)
  local op = nil
  if decoded and type(body) == 'table' and body['op_id'] then
    op = tostring(body['op_id'])
  end
  redis.call('SET', KEYS[3], op or '0')
  if op then
    redis.call('SET', KEYS[4], op, 'EX', '120')
  end
  return nxt
end
redis.call('SET', KEYS[3], '0')
redis.call('DEL', KEYS[4])
return false
