-- Local player's faction page. Store only persistent choices in the campaign.
-- One-shot balances, targets, unlocks and pool contents are always read live.
local function create_faction_actions(env)
    local api, data, M = {}, env.data, env.model
    local BUNDLE, OWNER = 'wh3pt_faction', 'wh3pt_faction_owner'
    local selected, active_count, turn_revision = {}, 0, 0

    local function identity(f)
        local key = f.subculture and f:subculture() or ''
        return f:name(), key, (key or ''):match('_sc_(%a%a%a)_') or ''
    end
    local function available(f, def)
        local name, _, race = identity(f)
        for _, gate in ipairs(def.gates) do
            if gate == name or gate == race then
                if not def.requires then return true end
                local ok, resource = pcall(env.resource, {id=def.requires})
                return ok and resource ~= nil
            end
        end
        return false
    end
    local function integer(raw, lo, hi)
        local n = tonumber(raw)
        assert(n and n >= lo and n <= hi and n == math.floor(n), '请输入 ' .. lo .. '～' .. hi .. ' 的整数')
        return n
    end
    local function require_player()
        local f = env.faction()
        assert(not M.busy, '请等待上次操作回读完成')
        assert(not env.paused() and cm:is_local_players_turn(true), '请在己方战略地图回合操作')
        return f
    end
    -- Never repeat a transaction while waiting for the model to catch up.
    local function verify(readback, undo, single)
        M.busy = true
        local function finish(last)
            local ok, passed, text = pcall(readback)
            if ok and not passed and not last then
                env.callback(function() finish(true) end, 0.25)
                return
            end
            M.busy = false
            env.guard(function()
                if (not ok or not passed) and undo then undo() end
                if not ok then error(passed) end
                assert(passed, text or '未能确认修改结果，请刷新')
                env.message(text)
            end)
            env.guard(env.render)
        end
        if env.paused() then finish(true) else env.callback(function() finish(single) end, 0.15) end
    end
    local function limits(resource, def)
        local lo, hi = def.min, def.max
        -- A native capacity can grow or shrink during play (food, ammunition, etc.).
        if resource.maximum_value then
            local ok, n = pcall(function() return resource:maximum_value() end)
            if ok and type(n) == 'number' and n >= lo then hi = math.min(2147483647, n) end
        end
        return lo, hi
    end
    local function resource_info(index, def)
        local r = env.resource(def)
        if not r then return end
        local value = r:value()
        if type(value) ~= 'number' then return end
        local lo, hi = limits(r, def)
        return {index=index, def=def, value=value, min=lo, max=hi, floor=selected[def.id]}
    end
    function api.resources(exclusive)
        env.faction()
        local rows, first_error = {}, nil
        for index, def in ipairs(data.resources) do
            if (exclusive and not def.overview_only) or (not exclusive and not def.faction_only) then
                local ok, row = pcall(resource_info, index, def)
                if ok and row then rows[#rows+1] = row end
                if not ok then first_error = first_error or row end
            end
        end
        if first_error and #rows == 0 and not exclusive then error(first_error) end
        if exclusive then
            table.sort(rows, function(a,b)
                if (a.def.floor == true) ~= (b.def.floor == true) then return a.def.floor == true end
                return a.index < b.index
            end)
        end
        return rows
    end
    local function transact(def, r, delta)
        if def.kind == 'influence' then
            cm:change_influence(env.faction():name(), delta)
            return
        end
        local factor = delta > 0 and def.gain or def.loss
        assert(factor and delta >= def.loss_min and delta <= def.gain_max, '此资源不支持该方向或幅度的修改')
        if def.region_group then cm:pooled_resource_factor_transaction(r, factor, delta)
        else cm:faction_add_pooled_resource(env.faction():name(), def.id, factor, delta) end
    end
    -- Also used by the existing overview card.
    function api.set_resource(index, raw)
        env.faction()
        assert(not M.busy, '请等待上次操作回读完成')
        local def = assert(data.resources[index], '未知资源')
        local r = assert(env.resource(def), '当前阵营没有此资源')
        local value = integer(raw, limits(r, def))
        local before, undo = r:value()
        if before == value then env.message('资源已是目标值'); return end
        if def.kind == 'sigils' then undo = r:set_value(value)
        else transact(def, r, value - before) end
        verify(function()
            local actual = assert(env.resource(def), '资源已失效'):value()
            if actual ~= value then return false, '游戏限制了资源修改：目标 ' .. value .. '，实际 ' .. actual end
            return true, def.label .. '：' .. before .. ' → ' .. actual
        end, undo, true)
    end

    -- Build and verify a single replaceable effect bundle. Neither stock nor
    -- personal settings can leak to another faction when changing campaigns.
    local function read_bundle(f)
        local list, amounts = f:effect_bundles(), {}
        for i=0,list:num_items()-1 do
            local b = list:item_at(i)
            if b:key() == BUNDLE then
                local effects = b:effects()
                for j=0,effects:num_items()-1 do
                    local e = effects:item_at(j)
                    amounts[e:key() .. '|' .. e:scope()] = e:value()
                end
                return amounts, true
            end
        end
        return amounts, false
    end
    local function matches(f, expected)
        local values, exists = read_bundle(f)
        if exists ~= (next(expected) ~= nil) then return false end
        for key, amount in pairs(expected) do
            if values[key] ~= amount then return false end
            values[key] = nil
        end
        return next(values) == nil
    end
    local function sync(f, want)
        local amounts, entries = {}, {}
        for _, def in ipairs(data.faction_perks or {}) do
            if want[def.id] and available(f, def) then
                for _, e in ipairs(def.effects) do
                    local key, value = e.key .. '|' .. e.scope, e.multiplier * want[def.id]
                    assert(not amounts[key], '阵营加成重复，请关闭后重试')
                    amounts[key] = value
                    entries[#entries+1] = {key=e.key, scope=e.scope, value=value, label=def.label}
                end
            end
        end
        if matches(f, amounts) then return end
        if #entries > 0 then
            local b = cm:create_new_custom_effect_bundle(BUNDLE)
            assert(b and not b:is_null_interface(), '缺少阵营专属效果包')
            b:set_duration(0)
            for _, e in ipairs(entries) do
                assert(b:add_effect(e.key, e.scope, e.value), '游戏拒绝此加成：' .. e.label)
            end
            cm:apply_custom_effect_bundle_to_faction(b, f)
        else
            cm:remove_effect_bundle(BUNDLE, f:name())
        end
        assert(matches(f, amounts), '阵营专属加成回读失败')
    end
    local function load_settings()
        local want = {}
        local saved = cm:get_saved_value(env.setting('faction', 'options'))
        if type(saved) == 'string' then
            for part in saved:gmatch('[^,]+') do
                local id, n = part:match('^([%w_]+)=(%d+)$')
                if id then want[id] = tonumber(n) end
            end
        end
        return want
    end
    function api.count() return active_count end
    function api.snapshot()
        local copy = {}
        for id, n in pairs(selected) do copy[id] = n end
        return copy
    end
    function api.apply(want)
        local f = env.faction()
        local clean, parts = {}, {}
        local function include(def, max)
            local n = want[def.id]
            if type(n) == 'number' and n > 0 and n <= max and n == math.floor(n) then
                clean[def.id] = n
                parts[#parts+1] = def.id .. '=' .. n
            end
        end
        for _, def in ipairs(data.faction_perks or {}) do
            if want[def.id] and available(f, def) then include(def, def.max) end
        end
        for index, def in ipairs(data.resources) do
            if def.floor and want[def.id] then
                local ok, info = pcall(resource_info, index, def)
                if ok and info then include(def, 2147483647) end
            end
        end
        local key = env.setting('faction', 'options')
        local previous, text = cm:get_saved_value(key) or '', table.concat(parts, ',')
        local ok, err = pcall(function()
            sync(f, clean)
            if previous ~= text then
                cm:set_saved_value(key, text)
                assert(cm:get_saved_value(key) == text, '未能保存阵营专属设置')
            end
            if active_count > 0 or #parts > 0 then cm:set_saved_value(OWNER, f:name()) end
        end)
        if not ok then
            if (cm:get_saved_value(key) or '') ~= previous then cm:set_saved_value(key, previous) end
            sync(f, selected)
            error(err)
        end
        selected, active_count = clean, #parts
        return previous ~= text
    end
    function api.reset()
        selected, active_count, turn_revision = {}, 0, turn_revision + 1
        local f = env.faction()
        local last = cm:get_saved_value(OWNER)
        if last and last ~= f:name() then
            local old = cm:get_faction(last)
            if old and not old:is_null_interface() then sync(old, {}) end
            cm:clear_saved_value(OWNER)
        end
        api.apply(load_settings())
    end
    function api.perk(index, raw)
        local f = require_player()
        local def = assert(data.faction_perks[index], '未知加成')
        assert(available(f, def), '此加成不属于当前阵营')
        local want = api.snapshot()
        want[def.id] = raw ~= false and integer(raw, 1, def.max) or nil
        api.apply(want)
        env.message(def.label .. (not want[def.id] and '已关闭' or def.count and '已开启，仅后续施放生效' or '已应用'))
    end
    function api.floor(index, raw)
        require_player()
        local def = assert(data.resources[index], '未知资源')
        assert(def.floor, '此资源不支持保底')
        local r = assert(env.resource(def), '当前阵营没有此资源')
        local _, hi = limits(r, def)
        local want = api.snapshot()
        want[def.id] = raw ~= false and integer(raw, 1, hi) or nil
        api.apply(want)
        env.message(def.label .. (want[def.id] and '每回合保底 ' .. want[def.id] or '保底已关闭'))
    end

    -- Pay a shortfall once per human turn, never on redraw or loading a save.
    -- A temporary lower capacity caps this payout without erasing the target.
    function api.turn()
        local owner = env.faction():name()
        if active_count == 0 then return end
        turn_revision = turn_revision + 1
        local revision = turn_revision
        local function pay(retries)
            if revision ~= turn_revision or owner ~= env.faction():name() or active_count == 0 then return end
            if M.busy or env.paused() or not cm:is_local_players_turn(true) then
                if retries > 0 then env.callback(function() env.guard(function() pay(retries-1) end) end, 0.4) end
                return
            end
            env.guard(function() sync(env.faction(), selected) end)
            local granted = {}
            for _, def in ipairs(data.resources) do
                if def.floor and selected[def.id] then
                    env.guard(function()
                        local r = assert(env.resource(def), def.label .. '保底暂不可用')
                        local _, hi = limits(r, def)
                        local before = r:value()
                        local target = math.min(selected[def.id], hi, before + (def.gain_max or 2147483647))
                        if target > before then
                            transact(def, r, target - before)
                            granted[#granted+1] = {def=def, target=target}
                        end
                    end)
                end
            end
            if #granted > 0 then
                env.callback(function()
                    if revision ~= turn_revision then return end
                    env.guard(function()
                        for _, request in ipairs(granted) do
                            local actual = env.resource(request.def)
                            assert(actual and actual:value() >= request.target, request.def.label .. '未达到保底，请检查原版上限')
                        end
                    end)
                    env.guard(env.render)
                end, 0.25)
            else env.guard(env.render) end
        end
        env.callback(function() env.guard(function() pay(4) end) end, 0.2)
    end

    local mechanics = create_faction_mechanics(env, verify, integer, limits)
    function api.model()
        local f = env.faction()
        local name, culture, race = identity(f)
        local info = {
            key=name, culture=culture, race=race,
            name=(data.faction_names or {})[name] or name,
            race_name=(data.subculture_names or {})[culture] or culture,
            resources=api.resources(true), perks={}, actions={}, chiefs={},
            ready=not M.busy and not env.paused() and cm:is_local_players_turn(true)
        }
        for i, def in ipairs(data.faction_perks or {}) do
            if available(f, def) then
                info.perks[#info.perks+1] = {index=i, def=def, value=selected[def.id]}
            end
        end
        mechanics.populate(f, info)
        return info
    end
    function api.act(id, raw, expected)
        local f = require_player()
        local name, culture, race = identity(f)
        mechanics.act(f, {key=name, culture=culture, race=race}, id, raw, expected)
    end
    function api.set(index, raw)
        require_player()
        assert(not data.resources[index].overview_only, '此资源仅在总览中显示')
        api.set_resource(index, raw)
    end
    return api
end
