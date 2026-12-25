local own = redis.call('GET', KEYS[1])
-- Путь из wait требует тот же резерв и одного отправителя, включая повтор сверки.
if ARGV[2] == '1' and (own or redis.call('GET', KEYS[3]) ~= ARGV[1]) then
  return 0
end
if own and tostring(own) ~= '' then
  if tostring(own) == ARGV[1] then
    return 1
  end
  return 0
end
local claim = redis.call('GET', KEYS[2])
if claim and tostring(claim) == ARGV[1] then
  local held = redis.call('GET', KEYS[3])
  if not held or tostring(held) == '0' or tostring(held) == '' then
    return 0
  end
  local reserved = redis.call('SET', KEYS[1], ARGV[1], 'NX', 'EX', '120')
  if not reserved then
    return 0
  end
  return 1
end
local ok = redis.call('SET', KEYS[1], ARGV[1], 'NX', 'EX', '120')
if not ok then
  return 0
end
redis.call('SET', KEYS[2], ARGV[1], 'EX', '120')
return 1
