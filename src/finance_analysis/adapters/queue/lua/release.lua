-- Счётчик и wait меняются только здесь.
-- held: payload уже забран из ожидания, но ещё не виден в потоке.
-- open: допуск ещё не записан в ожидание и не поставлен в поток.
local in_stream = tonumber(ARGV[1]) or 0
local keep = tonumber(ARGV[2]) or 0
local count = tonumber(redis.call('GET', KEYS[1]) or '0') or 0
local wait_len = tonumber(redis.call('LLEN', KEYS[2]) or '0') or 0
local opened = tonumber(redis.call('GET', KEYS[3]) or '0') or 0
local held = tonumber(redis.call('GET', KEYS[4]) or '0') or 0
if opened < 0 then opened = 0 end
if held < 0 then held = 0 end
if in_stream >= held then
  held = 0
  redis.call('SET', KEYS[4], '0')
end
local claim = redis.call('GET', KEYS[5])
if claim then
  local claimed = tostring(claim)
  for i = 3, #ARGV do
    if ARGV[i] == claimed then
      redis.call('DEL', KEYS[5])
    end
  end
end
if in_stream > 0 and wait_len > 0 then
  local seen = {}
  for i = 3, #ARGV do
    seen[ARGV[i]] = true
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
local absent = count - wait_len - in_stream - keep - opened - held
while absent > 0 do
  local left = redis.call('DECR', KEYS[1])
  if left < 0 then
    redis.call('SET', KEYS[1], '0')
    break
  end
  absent = absent - 1
end
if keep > 0 or in_stream > 0 or held > 0 or wait_len <= 0 then
  return false
end
local nxt = redis.call('LPOP', KEYS[2])
if not nxt then
  return false
end
redis.call('SET', KEYS[4], '1')
local decoded, body = pcall(cjson.decode, nxt)
if decoded and type(body) == 'table' and body['op_id'] then
  redis.call('SET', KEYS[5], tostring(body['op_id']), 'EX', '120')
end
return nxt
