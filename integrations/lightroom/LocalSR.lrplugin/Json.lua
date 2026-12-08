-- A small JSON reader and writer. Lightroom's Lua has no JSON library, and the files we
-- exchange with LocalSR are plain JSON. Pure Lua 5.1; no Lightroom modules.

local Json = {}

Json.MAX_BYTES = 4 * 1024 * 1024
Json.MAX_DEPTH = 32

local ESCAPES = {
  ['"'] = '"', ['\\'] = '\\', ['/'] = '/', b = '\b', f = '\f', n = '\n', r = '\r', t = '\t',
}

local function utf8_encode(code)
  if code < 0x80 then
    return string.char(code)
  elseif code < 0x800 then
    return string.char(0xC0 + math.floor(code / 0x40), 0x80 + code % 0x40)
  elseif code < 0x10000 then
    return string.char(0xE0 + math.floor(code / 0x1000), 0x80 + math.floor(code / 0x40) % 0x40, 0x80 + code % 0x40)
  end
  return string.char(
    0xF0 + math.floor(code / 0x40000),
    0x80 + math.floor(code / 0x1000) % 0x40,
    0x80 + math.floor(code / 0x40) % 0x40,
    0x80 + code % 0x40
  )
end

-- Reader ---------------------------------------------------------------------------------

local function skip_space(text, position)
  return text:find('[^ \t\r\n]', position) or (#text + 1)
end

local parse_value

local function parse_string(text, position)
  -- text:sub(position, position) is the opening quote.
  local pieces = {}
  local index = position + 1
  while true do
    local stop = text:find('["\\%c]', index)
    if not stop then
      error('unterminated string', 0)
    end
    local character = text:sub(stop, stop)
    if character == '"' then
      pieces[#pieces + 1] = text:sub(index, stop - 1)
      return table.concat(pieces), stop + 1
    elseif character == '\\' then
      pieces[#pieces + 1] = text:sub(index, stop - 1)
      local escape = text:sub(stop + 1, stop + 1)
      if escape == 'u' then
        local hex = text:match('^%x%x%x%x', stop + 2)
        if not hex then
          error('bad unicode escape', 0)
        end
        local code = tonumber(hex, 16)
        local after = stop + 6
        if code >= 0xD800 and code < 0xDC00 then
          local low = text:match('^\\u(%x%x%x%x)', after)
          local low_code = low and tonumber(low, 16)
          if low_code and low_code >= 0xDC00 and low_code < 0xE000 then
            code = 0x10000 + (code - 0xD800) * 0x400 + (low_code - 0xDC00)
            after = after + 6
          else
            error('lone surrogate', 0)
          end
        elseif code >= 0xDC00 and code < 0xE000 then
          error('lone surrogate', 0)
        end
        pieces[#pieces + 1] = utf8_encode(code)
        index = after
      elseif ESCAPES[escape] then
        pieces[#pieces + 1] = ESCAPES[escape]
        index = stop + 2
      else
        error('bad escape', 0)
      end
    else
      error('control character in string', 0)
    end
  end
end

local function parse_array(text, position, depth)
  if depth > Json.MAX_DEPTH then
    error('nesting too deep', 0)
  end
  local result = {}
  local index = skip_space(text, position + 1)
  if text:sub(index, index) == ']' then
    return result, index + 1
  end
  while true do
    local value
    value, index = parse_value(text, index, depth)
    result[#result + 1] = value
    index = skip_space(text, index)
    local character = text:sub(index, index)
    if character == ',' then
      index = skip_space(text, index + 1)
    elseif character == ']' then
      return result, index + 1
    else
      error('expected , or ] in array', 0)
    end
  end
end

local function parse_object(text, position, depth)
  if depth > Json.MAX_DEPTH then
    error('nesting too deep', 0)
  end
  local result = {}
  local index = skip_space(text, position + 1)
  if text:sub(index, index) == '}' then
    return result, index + 1
  end
  while true do
    if text:sub(index, index) ~= '"' then
      error('expected a string key', 0)
    end
    local key
    key, index = parse_string(text, index)
    index = skip_space(text, index)
    if text:sub(index, index) ~= ':' then
      error('expected : after key', 0)
    end
    local value
    value, index = parse_value(text, skip_space(text, index + 1), depth)
    result[key] = value
    index = skip_space(text, index)
    local character = text:sub(index, index)
    if character == ',' then
      index = skip_space(text, index + 1)
    elseif character == '}' then
      return result, index + 1
    else
      error('expected , or } in object', 0)
    end
  end
end

parse_value = function(text, position, depth)
  depth = depth or 0
  local character = text:sub(position, position)
  if character == '"' then
    return parse_string(text, position)
  elseif character == '{' then
    return parse_object(text, position, depth + 1)
  elseif character == '[' then
    return parse_array(text, position, depth + 1)
  elseif text:sub(position, position + 3) == 'true' then
    return true, position + 4
  elseif text:sub(position, position + 4) == 'false' then
    return false, position + 5
  elseif text:sub(position, position + 3) == 'null' then
    return nil, position + 4
  end
  local number = text:match('^-?%d+%.?%d*[eE]?[+-]?%d*', position)
  if number and number ~= '' and tonumber(number) then
    return tonumber(number), position + #number
  end
  error('unexpected character', 0)
end

--- Decodes `text`. Returns `value`, or `nil, message` when the text is not complete JSON.
--- A JSON null decodes to nil, so a key whose value is null is absent.
function Json.decode(text)
  if type(text) ~= 'string' then
    return nil, 'not a string'
  end
  if #text > Json.MAX_BYTES then
    return nil, 'document too large'
  end
  local ok, value, position = pcall(function()
    local start = skip_space(text, 1)
    local decoded, after = parse_value(text, start, 0)
    if skip_space(text, after) <= #text then
      error('trailing characters', 0)
    end
    return decoded, after
  end)
  if not ok then
    return nil, value
  end
  return value
end

-- Writer ---------------------------------------------------------------------------------

local function encode_string(value)
  local escaped = value:gsub('[%c"\\]', function(character)
    if character == '"' then
      return '\\"'
    elseif character == '\\' then
      return '\\\\'
    elseif character == '\n' then
      return '\\n'
    elseif character == '\r' then
      return '\\r'
    elseif character == '\t' then
      return '\\t'
    end
    return string.format('\\u%04x', character:byte())
  end)
  return '"' .. escaped .. '"'
end

local function is_array(table_value)
  local count = 0
  for key in pairs(table_value) do
    if type(key) ~= 'number' or key < 1 or key ~= math.floor(key) then
      return false
    end
    count = count + 1
  end
  return count == #table_value
end

local encode_value

encode_value = function(value)
  local kind = type(value)
  if kind == 'string' then
    return encode_string(value)
  elseif kind == 'number' then
    if value ~= value or value == math.huge or value == -math.huge then
      error('cannot encode a non-finite number', 0)
    end
    if value == math.floor(value) and math.abs(value) < 1e15 then
      return string.format('%d', value)
    end
    return string.format('%.14g', value)
  elseif kind == 'boolean' then
    return value and 'true' or 'false'
  elseif kind == 'table' then
    if next(value) == nil then
      return '[]'
    end
    local pieces = {}
    if is_array(value) then
      for index = 1, #value do
        pieces[index] = encode_value(value[index])
      end
      return '[' .. table.concat(pieces, ',') .. ']'
    end
    local keys = {}
    for key in pairs(value) do
      if type(key) ~= 'string' then
        error('object keys must be strings', 0)
      end
      keys[#keys + 1] = key
    end
    table.sort(keys)
    for _, key in ipairs(keys) do
      pieces[#pieces + 1] = encode_string(key) .. ':' .. encode_value(value[key])
    end
    return '{' .. table.concat(pieces, ',') .. '}'
  end
  error('cannot encode a ' .. kind, 0)
end

--- Encodes a table (objects with sorted keys, arrays) or a scalar. An empty table is an
--- empty array. Raises an error for functions, non-string keys and non-finite numbers.
function Json.encode(value)
  return encode_value(value)
end

return Json
