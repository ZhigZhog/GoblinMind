local _, GM = ...

-- ============ shared codec ============
-- hex + JSON-lite for GoblinMindDB op payloads, writ fields, the
-- audit trail, and Settings' feed staging — identical copies lived
-- in Orders/Writs/Audit/Settings. JEnc is the recursive writer (a
-- flat scalar map encodes identically to the old per-file OpJSON);
-- JDec reads back a flat {"k":scalar} object — all the wire carries.
-- Loads before Core so sim harnesses can pull it standalone.
GM.Codec = {}
function GM.Codec.Hex(s)
	return (s:gsub(".", function(c)
		return string.format("%02x", c:byte())
	end))
end
function GM.Codec.UnHex(h)
	if type(h) ~= "string" or h:find("[^0-9a-fA-F]") or #h % 2 ~= 0 then
		return nil
	end
	return (h:gsub("..", function(cc)
		return string.char(tonumber(cc, 16))
	end))
end
function GM.Codec.JEsc(s)
	return (tostring(s):gsub('[%z\1-\31\\"]', function(c)
		return string.format("\\u%04x", c:byte())
	end))
end
function GM.Codec.JEnc(v)
	local t = type(v)
	if t == "number" then return tostring(v) end
	if t == "boolean" then return v and "true" or "false" end
	if t == "string" then return '"' .. GM.Codec.JEsc(v) .. '"' end
	if t ~= "table" then return "null" end
	local isArr = true
	for k in pairs(v) do
		if type(k) ~= "number" then isArr = false break end
	end
	local parts = {}
	if isArr then
		for _, x in ipairs(v) do
			parts[#parts + 1] = GM.Codec.JEnc(x)
		end
		return "[" .. table.concat(parts, ",") .. "]"
	end
	for k, x in pairs(v) do
		parts[#parts + 1] = '"' .. GM.Codec.JEsc(k) .. '":'
			.. GM.Codec.JEnc(x)
	end
	return "{" .. table.concat(parts, ",") .. "}"
end
-- flat {"k":scalar} reader only — JEsc maps every embedded
-- quote/backslash to \uXXXX so bare " never appears inside string
-- values (the two-pass match stays safe)
function GM.Codec.JDec(s)
	if type(s) ~= "string" then return {} end
	local out = {}
	for k, v in s:gmatch('"([^"]-)":"(.-)"[,}]') do
		out[k] = v:gsub("\\u(%x%x%x%x)", function(x)
			return string.char(tonumber(x, 16) % 256)
		end)
	end
	for k, v in s:gmatch('"([^"]-)":([^",}]+)') do
		if v == "true" then out[k] = true
		elseif v == "false" then out[k] = false
		else out[k] = tonumber(v) end
	end
	return out
end

-- item/record keys arrive as "123" strings or 123 numbers depending
-- on who wrote the row — canonical numeric key for map lookups
function GM.ItemKey(id) return tonumber(id) or id end
