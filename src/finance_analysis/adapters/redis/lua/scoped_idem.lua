-- KEYS: точная пара меток, её старый неоднозначный ключ.
-- ARGV: ожидаемый резерв (пусто при создании), новое значение, TTL в секундах.
-- Хеш заведомо не SHA-256. При откате старый API вернёт 422 до выдачи ответа.
local guard = '{"hash":"scoped","status":"guard"}'
local legacy = redis.call('GET', KEYS[2])
if legacy and legacy ~= guard then return -1 end

local current = redis.call('GET', KEYS[1])
if ARGV[1] == '' then
  if current then return current end
elseif current ~= ARGV[1] then
  return 0
end

-- У нескольких независимых пар может быть общий старый ключ.
if legacy then
  redis.call('EXPIRE', KEYS[2], ARGV[3], 'GT')
else
  redis.call('SET', KEYS[2], guard, 'EX', ARGV[3])
end
redis.call('SET', KEYS[1], ARGV[2], 'EX', ARGV[3])
return 1
