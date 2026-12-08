-- Pure Lua 5.1-compatible SHA-256 and HMAC-SHA256 (zero external libraries, works in
-- Lightroom Classic Lua 5.1, LuaJIT, and Lua 5.4 alike).

local Hmac = {}

local MOD32 = 4294967296 -- 2^32

local K = {
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
}

local function band(a, b)
  local res, bit = 0, 1
  while a > 0 and b > 0 do
    local ra = a % 2
    local rb = b % 2
    if ra == 1 and rb == 1 then
      res = res + bit
    end
    a = (a - ra) / 2
    b = (b - rb) / 2
    bit = bit * 2
  end
  return res
end

local function bxor(a, b)
  local res, bit = 0, 1
  while a > 0 or b > 0 do
    local ra = a % 2
    local rb = b % 2
    if ra ~= rb then
      res = res + bit
    end
    a = (a - ra) / 2
    b = (b - rb) / 2
    bit = bit * 2
  end
  return res
end

local function bnot(a)
  return (MOD32 - 1) - (a % MOD32)
end

local function rshift(a, n)
  return math.floor((a % MOD32) / (2 ^ n))
end

local function rrotate(a, n)
  a = a % MOD32
  local p = 2 ^ n
  local lo = a % p
  return (a - lo) / p + lo * (MOD32 / p)
end

local function wordToBytes(w)
  local b1 = math.floor(w / 16777216) % 256
  local b2 = math.floor(w / 65536) % 256
  local b3 = math.floor(w / 256) % 256
  local b4 = w % 256
  return string.char(b1, b2, b3, b4)
end

--- Raw 32-byte SHA-256 digest of binary string `data`.
function Hmac.sha256(data)
  local len = #data
  local bitLen = len * 8
  local padZero = (55 - len) % 64
  local hi = math.floor(bitLen / MOD32)
  local lo = bitLen % MOD32
  local padded = data .. '\128' .. string.rep('\0', padZero) .. wordToBytes(hi) .. wordToBytes(lo)

  local h0 = 0x6a09e667
  local h1 = 0xbb67ae85
  local h2 = 0x3c6ef372
  local h3 = 0xa54ff53a
  local h4 = 0x510e527f
  local h5 = 0x9b05688c
  local h6 = 0x1f83d9ab
  local h7 = 0x5be0cd19
  local w = {}

  for offset = 1, #padded, 64 do
    for i = 0, 15 do
      local p = offset + i * 4
      local b1, b2, b3, b4 = padded:byte(p, p + 3)
      w[i + 1] = b1 * 16777216 + b2 * 65536 + b3 * 256 + b4
    end
    for i = 17, 64 do
      local v15 = w[i - 15]
      local s0 = bxor(bxor(rrotate(v15, 7), rrotate(v15, 18)), rshift(v15, 3))
      local v2 = w[i - 2]
      local s1 = bxor(bxor(rrotate(v2, 17), rrotate(v2, 19)), rshift(v2, 10))
      w[i] = (w[i - 16] + s0 + w[i - 7] + s1) % MOD32
    end

    local a, b, c, d, e, f, g, h = h0, h1, h2, h3, h4, h5, h6, h7
    for i = 1, 64 do
      local S1 = bxor(bxor(rrotate(e, 6), rrotate(e, 11)), rrotate(e, 25))
      local ch = bxor(band(e, f), band(bnot(e), g))
      local temp1 = (h + S1 + ch + K[i] + w[i]) % MOD32
      local S0 = bxor(bxor(rrotate(a, 2), rrotate(a, 13)), rrotate(a, 22))
      local maj = bxor(bxor(band(a, b), band(a, c)), band(b, c))
      local temp2 = (S0 + maj) % MOD32
      h = g
      g = f
      f = e
      e = (d + temp1) % MOD32
      d = c
      c = b
      b = a
      a = (temp1 + temp2) % MOD32
    end

    h0 = (h0 + a) % MOD32
    h1 = (h1 + b) % MOD32
    h2 = (h2 + c) % MOD32
    h3 = (h3 + d) % MOD32
    h4 = (h4 + e) % MOD32
    h5 = (h5 + f) % MOD32
    h6 = (h6 + g) % MOD32
    h7 = (h7 + h) % MOD32
  end

  return wordToBytes(h0) .. wordToBytes(h1) .. wordToBytes(h2) .. wordToBytes(h3)
    .. wordToBytes(h4) .. wordToBytes(h5) .. wordToBytes(h6) .. wordToBytes(h7)
end

local function toHex(raw)
  local out = {}
  for i = 1, #raw do
    out[i] = string.format('%02x', raw:byte(i))
  end
  return table.concat(out)
end

function Hmac.sha256Hex(data)
  return toHex(Hmac.sha256(data))
end

function Hmac.hmacSha256Hex(key, message)
  if #key > 64 then
    key = Hmac.sha256(key)
  end
  if #key < 64 then
    key = key .. string.rep('\0', 64 - #key)
  end
  local oPad, iPad = {}, {}
  for i = 1, 64 do
    local byte = key:byte(i)
    oPad[i] = string.char(bxor(byte, 0x5c))
    iPad[i] = string.char(bxor(byte, 0x36))
  end
  local inner = Hmac.sha256(table.concat(iPad) .. message)
  return toHex(Hmac.sha256(table.concat(oPad) .. inner))
end

function Hmac.constantTimeEqual(a, b)
  if type(a) ~= 'string' or type(b) ~= 'string' or #a ~= #b then
    return false
  end
  local diff = 0
  for i = 1, #a do
    diff = diff + bxor(a:byte(i), b:byte(i))
  end
  return diff == 0
end

return Hmac
