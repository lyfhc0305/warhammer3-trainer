-- Only the local human faction can receive this single, replaceable bundle.
local function create_buffs(env)
    local api, selected, count = {}, {}, 0
    local catalog = env.catalog or {}
    local link = buff_link(catalog)
    local bundle_key, owner_key = 'wh3pt_special', 'wh3pt_special_owner'
    local published

    local function read(f)
        local list = f:effect_bundles()
        for i = 0, list:num_items()-1 do
            local b = list:item_at(i)
            if b:key() == bundle_key then
                local values, effects = {}, b:effects()
                for j = 0, effects:num_items()-1 do
                    local e = effects:item_at(j)
                    values[e:key() .. '|' .. e:scope()] = e:value()
                end
                return values
            end
        end
    end
    local function matches(actual, want)
        local n = 0
        for _, def in ipairs(catalog) do
            if want[def.id] and def.effect then
                local v = actual and actual[def.effect .. '|' .. (def.scope or 'faction_to_force_own')]
                if not v or math.abs(v - (def.value or 1)) > .001 then return false end
                n = n + 1
            end
        end
        if not actual then return n == 0 end
        if n == 0 then return false end
        for _ in pairs(actual) do n = n - 1 end
        return n == 0
    end
    local function sync(f, want, migrating)
        if matches(read(f), want) then return end
        local bundle
        for _, def in ipairs(catalog) do
            if want[def.id] and def.effect then
                if not bundle then
                    bundle = cm:create_new_custom_effect_bundle(bundle_key)
                    assert(bundle and not bundle:is_null_interface(), '缺少特殊 Buff 效果包')
                    bundle:set_duration(0)
                end
                local ok, added = pcall(function()
                    return bundle:add_effect(def.effect, def.scope or 'faction_to_force_own', def.value or 1)
                end)
                if not ok or not added then
                    assert(migrating, '游戏拒绝添加 ' .. def.label)
                    want[def.id] = nil
                end
            end
        end
        if migrating and matches(nil, want) then bundle = nil end
        if bundle then cm:apply_custom_effect_bundle_to_faction(bundle, f)
        else cm:remove_effect_bundle(bundle_key, f:name()) end
        assert(matches(read(f), want), '特殊 Buff 回读失败，请重试')
    end
    local function saved_selection()
        local want = {}
        for id in (cm:get_saved_value(env.setting('buffs','selected')) or ''):gmatch('[%w_]+') do want[id] = true end
        return want
    end
    function api.snapshot()
        if #catalog == 0 then return saved_selection() end
        local copy = {}
        for id in pairs(selected) do copy[id] = true end
        return copy
    end
    function api.count() return count end
    function api.has(def) return selected[def.id] == true end
    function api.apply(want, migrating)
        local f, ids, clean = env.faction(), {}, {}
        if #catalog == 0 then sync(f, {}); return false end
        for _, def in ipairs(catalog) do
            if want[def.id] then clean[def.id] = true end
            for _, alias in ipairs(def.aliases or {}) do
                if want[alias] then clean[def.id] = true end
            end
        end
        -- A missing optional catalog should not erase saved Mod choices.
        -- Keep them out of the active count and never apply unknown effects.
        local dormant, active_count = {}, 0
        for id, enabled in pairs(want) do
            if enabled and #id == 14 and id:match('^m_[0-9a-f]+$') and not clean[id] then
                dormant[id] = true
            end
        end
        for _, def in ipairs(catalog) do
            for _, alias in ipairs(def.aliases or {}) do dormant[alias] = nil end
        end
        local key, text = env.setting('buffs','selected'), nil
        local previous = cm:get_saved_value(key) or ''
        local ok, err = pcall(function()
            sync(f, clean, migrating)
            for _, def in ipairs(catalog) do
                if clean[def.id] then ids[#ids+1] = def.id end
            end
            active_count = #ids
            local missing = {}
            for id in pairs(dormant) do missing[#missing+1] = id end
            table.sort(missing)
            for _, id in ipairs(missing) do
                ids[#ids+1], clean[id] = id, true
            end
            text = table.concat(ids, ',')
            if previous ~= text then
                cm:set_saved_value(key, text)
                assert(cm:get_saved_value(key) == text, '未能保存特殊 Buff')
            end
        end)
        if not ok then
            if (cm:get_saved_value(key) or '') ~= previous then cm:set_saved_value(key, previous) end
            sync(f, selected)
            error(err)
        end
        selected, count = clean, active_count
        return previous ~= text
    end
    function api.toggle(index)
        env.faction()
        local def = assert(catalog[index], '请选择有效的 Buff')
        local want = api.snapshot()
        want[def.id] = not want[def.id]
        api.apply(want)
        local tip = def.attr and '手动战斗生效' or def.ability and '进入战斗后生效' or '已生效'
        env.message(def.label .. ' · ' .. (selected[def.id] and tip or '已关闭'))
    end
    function api.ensure() sync(env.faction(), selected) end
    function api.reset()
        local f = env.faction()
        selected, count, published = {}, 0, nil
        local last = cm:get_saved_value(owner_key)
        if last and last ~= f:name() then
            local old = cm:get_faction(last)
            if old and not old:is_null_interface() then sync(old, {}) end
        end
        cm:set_saved_value(owner_key, f:name())
        api.apply(saved_selection(), true)
        if cm:get_saved_value(env.setting('buffs', 'battle_pending')) == true then api.collect() end
    end
    function api.publish()
        if #catalog == 0 then return end
        api.ensure()
        core:svr_save_bool('wh3pt_buff_changed', false)
        link.write('wh3pt_buff_in_', selected)
        cm:set_saved_value(env.setting('buffs', 'battle_pending'), true)
        published = env.faction():name()
    end
    function api.collect()
        local f = env.faction()
        local pending_key = env.setting('buffs', 'battle_pending')
        if published ~= f:name() and cm:get_saved_value(pending_key) ~= true then return end
        cm:clear_saved_value(pending_key)
        if core:svr_load_bool('wh3pt_buff_changed') and core:svr_load_string('wh3pt_magic_owner') == f:name() then
            local changes = assert(link.read('wh3pt_buff_out_'), '战斗 Buff 记录不完整')
            local want = api.snapshot()
            for _, def in ipairs(catalog) do
                if def.attr or (def.ability and selected[def.id]) then want[def.id] = changes[def.id] end
            end
            api.apply(want)
            core:svr_save_bool('wh3pt_buff_changed', false)
        end
        published = nil
    end
    return api
end

