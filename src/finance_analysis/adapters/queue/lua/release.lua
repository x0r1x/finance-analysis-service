-- Счётчик и wait меняются только здесь.
-- held: op_id забран из ожидания и ещё не появился в потоке. Чужой держатель его не снимает.
-- open: допуск ещё не записан в ожидание и не поставлен в поток.
local in_stream = tonumber(ARGV[1]) or 0
local keep = tonumber(ARGV[2]) or 0
local count = tonumber(redis.call('GET', KEYS[1]) or '0') or 0
local wait_len = tonumber(redis.call('LLEN', KEYS[2]) or '0') or 0
local opened = tonumber(redis.call('GET', KEYS[3]) or '0') or 0
if opened < 0 then opened = 0 end
local n_covered = tonumber(ARGV[3]) or 0
local function covered(value)
  local text = tostring(value)
  for i = 0, n_covered - 1 do
    if ARGV[4 + i] == text then
      return true
    end
  end
  return false
end
local resolve_count_at = 4 + n_covered
local n_resolve = tonumber(ARGV[resolve_count_at]) or 0
local terminal = ARGV[resolve_count_at + 1 + n_resolve]
local held_raw = redis.call('GET', KEYS[4])
local owned = redis.call('GET', KEYS[7])
-- После чтения журнала передача могла уже смениться или начаться.
if terminal and terminal ~= '' then
  if held_raw ~= terminal or owned or in_stream > 0 then
    return false
  end
  redis.call('SET', KEYS[4], '0')
  held_raw = nil
end
local held = 0
if held_raw and held_raw ~= '0' and held_raw ~= '' then
  if covered(held_raw) then
    redis.call('SET', KEYS[4], '0')
  else
    held = 1
  end
end
local own_active = false
if owned and tostring(owned) ~= '' then
  if covered(owned) then
    redis.call('DEL', KEYS[7])
  else
    own_active = true
  end
end
for i = 0, n_resolve - 1 do
  local removed = redis.call('SREM', KEYS[6], ARGV[resolve_count_at + 1 + i])
  if removed == 1 then
    local left = redis.call('DECR', KEYS[3])
    if left < 0 then
      redis.call('SET', KEYS[3], '0')
    end
  end
end
opened = tonumber(redis.call('GET', KEYS[3]) or '0') or 0
if opened < 0 then opened = 0 end
if in_stream > 0 and wait_len > 0 then
  local seen = {}
  for i = 0, n_covered - 1 do
    seen[ARGV[4 + i]] = true
  end
  local items = redis.call('LRANGE', KEYS[2], 0, -1)
  for _, raw in ipairs(items) do
    local ok, body = pcall(cjson.decode, raw)
    if ok and type(body) == 'table' and body['op_id'] and seen[tostring(body['op_id'])] then
      local removed = redis.call('LREM', KEYS[2], 1, raw)
      if removed > 0 then
        wait_len = wait_len - 1
      end
    end
  end
end
if own_active and keep < 1 then
  keep = 1
end
local absent = count - wait_len - in_stream - keep - opened - held
while absent > 0 do
  local left = redis.call('DECR', KEYS[1])
  if left < 0 then
    redis.call('SET', KEYS[1], '0')
    break
  end
  absent = absent - 1
end
-- Восстановление потерянного сообщения без wait уже получило право отправки.
if in_stream == 0 and held == 0 then
  if own_active then
    redis.call('SET', KEYS[8], owned)
  elseif keep == 0 and opened == 0 then
    redis.call('SET', KEYS[8], '0')
  end
end
if keep > 0 or in_stream > 0 or held > 0 or wait_len <= 0 then
  return false
end
local nxt = redis.call('LPOP', KEYS[2])
if not nxt then
  return false
end
local decoded, body = pcall(cjson.decode, nxt)
local op = nil
if decoded and type(body) == 'table' and body['op_id'] then
  op = tostring(body['op_id'])
end
redis.call('MSET', KEYS[4], op or '0', KEYS[8], op or '0')
if op then
  redis.call('SET', KEYS[5], op, 'EX', '120')
end
return nxt
