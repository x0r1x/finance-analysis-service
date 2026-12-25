-- Повтор до XACK не должен ни уменьшать n, ни забирать чужой следующий payload.
local owner = redis.call('GET', KEYS[5])
if not owner then
  -- До обновления отдельного ключа допуска не было.
  local held = redis.call('GET', KEYS[3])
  owner = held and held ~= '0' and held or redis.call('GET', KEYS[4])
end
if ARGV[1] ~= '' and owner and owner ~= ARGV[1] then
  return false
end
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
  redis.call('MSET', KEYS[3], op or '0', KEYS[5], op or '0')
  if op then
    redis.call('SET', KEYS[4], op, 'EX', '120')
  end
  return nxt
end
-- Следующий допуск уже может быть открыт, пока payload ещё не попал в wait.
redis.call('MSET', KEYS[3], '0', KEYS[5], '0')
redis.call('DEL', KEYS[4])
return false
