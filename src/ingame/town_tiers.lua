-- The DB supplies separate town records. Only the local human in a single
-- player campaign may have their restrictions removed, never an entire race.
local function create_town_tiers(env)
    local api, data = {}, env.data
    local expansion = env.expansion
    local reason = expansion and 'wh3pt_slots_locked' or 'wh3pt_town_locked'
    local installed = data.installed == true
    local owner, enabled, ready, applied = nil, false, false, {}
    local custom, all, missing = {}, {}, {}
    for _, group in pairs(data.locks) do
        for _, key in ipairs(group) do
            if not custom[key] then
                custom[key] = true
                all[#all + 1] = key
            end
        end
    end
    table.sort(all)
    local function local_player(f)
        return not cm:is_multiplayer() and f and not f:is_null_interface() and f:is_human()
            and f:name() == cm:get_local_faction_name(true)
    end
    -- The two gravecall upgrades must still respect the native recruitment
    -- rituals (or the separate, explicit mortarch building unlock).
    local function ritual_locks(f)
        local locked = {}
        if expansion then return locked end
        local config = nag_mortarchs_config
        if not config or f:name() ~= config.faction_key
            or cm:get_saved_value('wh3pt_' .. f:name() .. '_mortarchs_buildings_unlocked') then return locked end
        for ritual, building in pairs(config.locked_buildings_ritual or {}) do
            local ok, done = pcall(function()
                return f:rituals():ritual_status(ritual):already_completed_in_chain()
            end)
            if not (ok and done) and not cm:get_saved_value(env.setting('town_tiers', ritual)) then
                locked['wh3pt_m_' .. building] = true
            end
        end
        return locked
    end
    local function restrict(name, culture, allow, locked)
        local failure
        local function add(key)
            return cm:add_event_restricted_building_record_for_faction(key, name, reason)
        end
        -- A partial batch must never be cached as complete. The game normally
        -- returns nil on success. Also handle an explicit rejection.
        applied[name] = nil
        local function set_group(keys)
            for _, key in ipairs(keys) do
                if allow and not locked[key] then
                    local result = cm:remove_event_restricted_building_record_for_faction(key, name)
                    assert(result ~= false, '小城建筑解锁失败：' .. key)
                else
                    local ok, result = pcall(add, key)
                    if not ok or result == false then ok, result = pcall(add, key) end
                    if not ok or result == false then failure = failure or key end
                end
            end
        end
        -- Vanilla availability narrows the batch for performance only.
        if culture and culture ~= '' then
            set_group(data.locks['*'] or {})
            set_group(data.locks[culture] or {})
        else
            set_group(all)
        end
        if failure then
            ready = false
            missing[name] = culture or ''
            error('小城建筑限制未完成，请重试：' .. name .. ' / ' .. failure)
        end
        missing[name] = nil
        applied[name] = {culture=culture, allow=allow, locked=locked}
    end
    local function apply(f, want, force)
        if not f or (f.is_null_interface and f:is_null_interface()) then return end
        local name, culture = f:name(), f.culture and f:culture()
        local allow = want and name == owner and local_player(f) or false
        local last = applied[name]
        if not force and last and last.allow == allow and last.culture == culture then return end
        if last and last.allow and last.culture ~= culture then restrict(name, last.culture, false) end
        restrict(name, culture, allow, allow and ritual_locks(f) or nil)
    end
    function api.enabled()
        return ready and enabled and owner == cm:get_local_faction_name(true) and local_player(cm:get_faction(owner))
    end
    function api.ready() return ready end
    function api.permits(key)
        if not custom[key] then return true end
        local current = applied[owner]
        return api.enabled() and current and current.allow and not current.locked[key]
    end
    local function set_player(f, want, force)
        local ok, err = pcall(apply, f, want, force)
        if not ok then
            ready, enabled = false, false
            apply(f, false, true)
            error(err)
        end
        enabled = want
    end
    function api.reset()
        ready, enabled = false, false
        local previous = owner
        owner = cm:get_local_faction_name(true)
        local f = cm:get_faction(owner)
        assert(local_player(f), '仅支持当前单人战役玩家')
        assert(cm.add_event_restricted_building_record_for_faction,
            '当前游戏缺少建筑限制接口')
        local factions, failure = cm:model():world():faction_list(), nil
        local function protect(fn, ...)
            local ok, err = pcall(fn, ...)
            if not ok then failure = failure or err end
        end
        if previous and owner ~= previous and applied[previous] and applied[previous].allow then
            protect(restrict, previous, applied[previous].culture, false)
        end
        protect(apply, f, false)
        for i = 0, factions:num_items() - 1 do
            local other = factions:item_at(i)
            if other and not other:is_null_interface() and other:name() ~= owner then
                protect(apply, other, false)
            end
        end
        -- A revived faction can appear in an event before the world list.
        if not failure then
            for name, culture in pairs(missing) do protect(restrict, name, culture, false) end
        end
        if failure then error(failure) end
        set_player(f, installed)
        ready = true
    end
    function api.ensure()
        if not ready then api.reset() end
    end
    function api.refresh_rituals()
        if api.enabled() then set_player(env.faction(), true, true) end
    end
    -- A conquered slot must not continue providing its old owner's bonuses.
    -- Re-read ownership after the transfer has settled. Never remove a native key.
    local function clear_ai_region(region)
        if not region or region:is_null_interface() then return end
        local f = region:owning_faction()
        if not f or f:is_null_interface() or f:is_human() then return end
        local slots = region:slot_list()
        for i = slots:num_items() - 1, 0, -1 do
            local slot = slots:item_at(i)
            if slot and not slot:is_null_interface() and slot:has_building()
                and custom[slot:building():name()] then
                cm:region_slot_instantly_dismantle_building(slot)
            end
        end
    end
    local function check_transfer(c, target, by_region)
        if cm:is_multiplayer() then return end
        if by_region then
            local key = c:region():name()
            local cb = env.callback or function(fn, delay) cm:callback(fn, delay) end
            cb(function()
                env.guard(function() clear_ai_region(cm:get_region(key)) end)
            end, 0.2)
        elseif not target:is_human() then
            local regions = target:region_list()
            for i = 0, regions:num_items() - 1 do clear_ai_region(regions:item_at(i)) end
        end
    end
    -- Catch new and revived AI factions without touching any vanilla keys.
    for _, event in ipairs({'FactionTurnStart', 'RegionFactionChangeEvent'}) do
        local id = (expansion and 'wh3pt_slots_' or 'wh3pt_towns_') .. event
        local by_region = event == 'RegionFactionChangeEvent'
        core:remove_listener(id)
        core:add_listener(id, event, true, function(c)
            env.guard(function()
                if cm:is_multiplayer() then return end
                if owner ~= cm:get_local_faction_name(true) then env.faction() end
                local target
                if by_region then target = c:region():owning_faction() else target = c:faction() end
                if target and not target:is_null_interface() then
                    if target:name() == owner then
                        if not ready then api.reset() else set_player(target, api.enabled(), by_region) end
                    else
                        apply(target, false, by_region)
                    end
                    if expansion then check_transfer(c, target, by_region) end
                end
            end)
        end, true)
    end
    if expansion then return api end
    core:remove_listener('wh3pt_towns_ritual')
    core:add_listener('wh3pt_towns_ritual', 'RitualCompletedEvent', true, function(c)
        env.guard(function()
            if not nag_mortarchs_config or owner ~= nag_mortarchs_config.faction_key
                or not local_player(c:performing_faction()) then return end
            local ritual = c:ritual():ritual_key()
            if (nag_mortarchs_config.locked_buildings_ritual or {})[ritual] then
                cm:set_saved_value(env.setting('town_tiers', ritual), true)
                api.refresh_rituals()
            end
        end)
    end, true)
    return api
end
