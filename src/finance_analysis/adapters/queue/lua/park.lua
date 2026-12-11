local parsed, body = pcall(cjson.decode, ARGV[1])
if not parsed or type(body) ~= 'table' or not body['op_id'] then
  redis.call('RPUSH', KEYS[1], ARGV[1])
  return 1
end
local op = tostring(body['op_id'])
local claim = redis.call('GET', KEYS[2])
if claim and tostring(claim) == op then
  return 0
end
local items = redis.call('LRANGE', KEYS[1], 0, -1)
for _, raw in ipairs(items) do
  local ok, row = pcall(cjson.decode, raw)
  if ok and type(row) == 'table' and row['op_id'] and tostring(row['op_id']) == op then
    return 0
  end
end
redis.call('RPUSH', KEYS[1], ARGV[1])
return 1
