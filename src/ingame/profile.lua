-- One explicitly saved profile, shared by single-player campaigns. Use the
-- same persistent game API as the battle hotkey. Only ASCII data is stored.
local function create_profile(catalog, units, reserve_def, validate, belongs, rank_def)
    local api = {}
    local key, chunk_size = 'wh3pt_profile_v1', 200
    local substring, byte = string.sub_lua or string.sub, string.byte_lua or string.byte
    local switches = {'native', 'auto_skills', 'auto_upgrade', 'mortarchs'}
    local function checksum(text)
        local n = 0
        for i = 1, #text do n = (n * 131 + byte(text, i)) % 2147483647 end
        return tostring(n)
    end
    local function encode(snap, faction)
        local rows = {}
        local function put(name, value)
            rows[#rows + 1] = name .. '=' .. tostring(value) .. ';'
        end
        for _, name in ipairs(switches) do put(name, snap[name] and 1 or 0) end
        put('full_map', snap.full_map and 1 or 0)
        put('buffs', 1)
        for id in pairs(snap.buffs or {}) do put('buff.' .. id, 1) end
        put('points_per_rank', validate(rank_def, snap.points_per_rank))
        put('reserve', validate(reserve_def, snap.auto_upgrade_reserve))
        put('input.auto_upgrade', validate(reserve_def, snap.inputs.auto_upgrade))
        for _, def in ipairs(catalog) do
            local id, active = def.id, snap.features[def.id]
            put('active.' .. id, active and validate(def, active) or 'off')
            if not def.toggle then put('input.' .. id, validate(def, snap.inputs[id])) end
        end
        assert(not (snap.features.healing and snap.features.revive), '两种回血能力不能同时开启')
        -- The master switch follows the new faction. A custom subset instead
        -- identifies specific units, even if they change from own to foreign.
        local all = not next(snap.native_excluded)
        put('own_all', all and 1 or 0)
        for _, def in ipairs(units) do
            local own = belongs(def, faction)
            if (own and not all and not snap.native_excluded[def.id])
                or (not own and snap.native_selected[def.id]) then put((def.mod and 'modunit.' or 'unit.') .. def.id, 1) end
        end
        return table.concat(rows)
    end
    local function decode(text, faction)
        local fields = {}
        for row in text:gmatch('([^;]+);') do
            local name, value = row:match('^([%w_.%-]+)=([^%s]+)$')
            assert(name and not fields[name], '配置格式无效')
            fields[name] = value
        end
        local function flag(name)
            local raw = fields[name]
            assert(raw == '0' or raw == '1', '配置开关无效')
            return raw == '1'
        end
        local snap = {features={}, inputs={}, native_selected={}, native_excluded={}}
        for _, name in ipairs(switches) do snap[name] = flag(name) end
        -- Older profiles leave the current campaign's map preference alone.
        if fields.full_map then snap.full_map = flag('full_map') end
        snap.points_per_rank = validate(rank_def, fields.points_per_rank or 1)
        snap.auto_upgrade_reserve = validate(reserve_def, fields.reserve or reserve_def.default)
        snap.inputs.auto_upgrade = validate(reserve_def, fields['input.auto_upgrade'] or fields.reserve or reserve_def.default)
        for _, def in ipairs(catalog) do
            local id, raw = def.id, fields['active.' .. def.id]
            if raw and raw ~= 'off' then snap.features[id] = validate(def, raw) end
            if not def.toggle then snap.inputs[id] = validate(def, fields['input.' .. id] or def.default) end
        end
        assert(not (snap.features.healing and snap.features.revive), '两种回血能力不能同时开启')
        local all = flag('own_all')
        -- The first campaign scan may still be running when a profile loads.
        -- Only keys confirmed by the live roster can activate stock changes.
        snap.mod_choices = {}
        for name in pairs(fields) do
            local id = name:match('^modunit%.([%w_.%-]+)$')
            if id and flag(name) then snap.mod_choices[id] = true end
        end
        for _, def in ipairs(units) do
            local name = (def.mod and 'modunit.' or 'unit.') .. def.id
            if def.preloaded and not fields[name] then name='unit.'..def.id end
            local selected = fields[name] and flag(name)
            if belongs(def, faction) then
                if not all and not selected then snap.native_excluded[def.id] = true end
            elseif selected then snap.native_selected[def.id] = true end
        end
        if fields.buffs then
            snap.buffs = {}
            for name in pairs(fields) do
                local id = name:match('^buff%.([%w_]+)$')
                if id and flag(name) then snap.buffs[id] = true end
            end
        end
        return snap
    end

    -- Write short, verified strings to the inactive slot. Commit its header
    -- last so a failed write cannot replace the previous profile with a prefix.
    local function get(name)
        local ok, value = pcall(function() return core:svr_load_registry_string(name) end)
        assert(ok, '游戏无法读取本机配置')
        return value or ''
    end
    local function put(name, value)
        local ok = pcall(function() core:svr_save_registry_string(name, value) end)
        assert(ok and get(name) == value, '配置写入失败，请检查游戏保存权限')
    end
    function api.save(snap, faction)
        local text = encode(snap, faction)
        local slot = get(key):match('^a:') and 'b' or 'a'
        local count = math.ceil(#text / chunk_size)
        assert(count <= 512, '配置过大')
        for i = 1, count do
            put(key .. slot .. i, substring(text, (i - 1) * chunk_size + 1, i * chunk_size))
        end
        put(key, slot .. ':' .. count .. ':' .. checksum(text))
    end
    function api.load(faction)
        local header = get(key)
        assert(header ~= '', '未找到配置，请先在原战役保存配置')
        local slot, count, digest = header:match('^([ab]):(%d+):(%d+)$')
        count = tonumber(count)
        assert(count and count >= 1 and count <= 512, '配置损坏，请重新保存')
        local chunks = {}
        for i = 1, count do chunks[i] = get(key .. slot .. i) end
        local text = table.concat(chunks)
        assert(checksum(text) == digest, '配置不完整，请重新保存')
        return decode(text, faction)
    end
    return api
end
