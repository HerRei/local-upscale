local H = require 'harness'
local Json = require 'Json'
local test, eq = H.test, H.eq

test('decodes objects, arrays, numbers, booleans and null', function()
  local value = Json.decode('{"a": [1, 2.5, -3e2], "b": true, "c": false, "d": null, "e": {"f": "g"}}')
  eq(value.a, { 1, 2.5, -300 })
  eq(value.b, true)
  eq(value.c, false)
  eq(value.d, nil)
  eq(value.e.f, 'g')
end)

test('decodes escapes and unicode, including a surrogate pair', function()
  eq(Json.decode('"a\\n\\t\\"\\\\\\/b"'), 'a\n\t"\\/b')
  eq(Json.decode('"\\u00e4\\u20ac"'), '\195\164\226\130\172')
  eq(Json.decode('"\\ud83d\\ude00"'), '\240\159\152\128')
  eq(Json.decode('"caf\195\169"'), 'caf\195\169')
end)

test('a Windows path in a string survives', function()
  eq(Json.decode('{"p":"C:\\\\Users\\\\me\\\\a b.tif"}').p, 'C:\\Users\\me\\a b.tif')
end)

test('text that is not complete JSON gives nil and a message, never an error', function()
  for _, text in ipairs({ '', '{', '{"a":', '{"a":1', '[1,2', '"abc', '{"a" 1}', '{"a":1} x', 'nul', '{"a":"\\ud83d"}', '{"a":"\\udc00"}', '{"a":"\n"}' }) do
    local value, message = Json.decode(text)
    eq(value, nil, text)
    H.truthy(message, 'message for ' .. text)
  end
  local value = Json.decode(nil)
  eq(value, nil)
end)

test('encodes with sorted keys, escapes and integers without a decimal point', function()
  eq(Json.encode({ b = 1, a = 'x"y\\z\n', c = { 1, 2 }, d = true, e = 2.5 }),
    '{"a":"x\\"y\\\\z\\n","b":1,"c":[1,2],"d":true,"e":2.5}')
  eq(Json.encode('\1'), '"\\u0001"')
  eq(Json.encode({}), '[]')
  eq(Json.encode('caf\195\169'), '"caf\195\169"')
end)

test('encode refuses what JSON cannot hold', function()
  H.throws(function() Json.encode(function() end) end, 'cannot encode')
  H.throws(function() Json.encode(0 / 0) end, 'non%-finite')
  H.throws(function() Json.encode({ [1] = 'a', x = 'b' }) end, 'keys')
end)

test('what is encoded decodes to the same value', function()
  local original = { files = { 'C:\\a b\\c.tif', '/x/y z.tif' }, n = 12, flag = false, name = 'M\195\188ller' }
  eq(Json.decode(Json.encode(original)), original)
end)

test('deeply nested or oversized JSON documents are refused', function()
  local deep = string.rep('[', Json.MAX_DEPTH + 2) .. string.rep(']', Json.MAX_DEPTH + 2)
  local decoded, err = Json.decode(deep)
  eq(decoded, nil)
  H.truthy(err:find('nesting'))
  local big = string.rep(' ', Json.MAX_BYTES + 1)
  local decodedBig, errBig = Json.decode(big)
  eq(decodedBig, nil)
  H.truthy(errBig:find('large'))
end)
