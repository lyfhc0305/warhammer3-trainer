-- Both runtimes use the same ordered, pack-local battle catalog. Save games
-- and profiles use stable IDs instead, so an update can reorder the catalog.
local function buff_link(catalog)
    local defs, api = {}, {}
    local tag = catalog[#catalog] and catalog[#catalog].mod_token or ''
    local sub = string.sub_lua or string.sub
    for _, def in ipairs(catalog) do
        if def.attr or def.ability then defs[#defs + 1] = def end
    end
    function api.write(key, selected)
        core:svr_save_string(key .. 'catalog', tag)
        local bits = {}
        for i, def in ipairs(defs) do bits[i] = selected[def.id] and '1' or '0' end
        local value = table.concat(bits)
        for i = 1, #value, 180 do
            local part = sub(value, i, i + 179)
            core:svr_save_string(key .. i, part)
            assert(core:svr_load_string(key .. i) == part, '无法保存战斗 Buff')
        end
    end
    function api.read(key)
        if (core:svr_load_string(key .. 'catalog') or '') ~= tag then return end
        local parts, result = {}, {}
        for i = 1, #defs, 180 do
            local part = core:svr_load_string(key .. i)
            if type(part) ~= 'string' or #part ~= math.min(180, #defs-i+1) or part:match('[^01]') then return end
            parts[#parts+1] = part
        end
        local value = table.concat(parts)
        for i, def in ipairs(defs) do
            if sub(value,i,i) == '1' then result[def.id] = true end
        end
        return result
    end
    return api
end

local function buff_matches(def, query)
    local find = string.find_lua or string.find
    local lower = string.lower_lua or string.lower
    return query == '' or find(lower(def.label .. ' ' .. def.hint .. ' ' .. def.key .. ' ' .. def.group .. ' ' .. (def.tags or '') .. ' ' .. (def.mod or '')), lower(query), 1, true)
end

