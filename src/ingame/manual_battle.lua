-- Campaign attributes are preferences until the engine commits to a manual battle.
-- BattleBeingFought.is_autoresolved is the engine decision, not a guessed UI click.
local function create_manual_battle(env)
    local api, dirty = {}, false
    local function log(text)
        local logger = type(ModLog) == 'function' and ModLog or out
        logger('[WH3PT manual] ' .. text)
    end
    function api.read(def)
        env.faction()
        if cm:get_saved_value(env.setting(def.id, 'manual_enabled')) ~= true then return false, nil end
        return true, env.validate(def, cm:get_saved_value(env.setting(def.id, 'value')))
    end
    function api.set(def, value)
        env.faction()
        if not def.battle_setting then
            cm:remove_effect_bundle('wh3pt_' .. def.id, env.faction():name())
            assert(not env.read_model(def), '旧战役加成仍存在：' .. def.label)
        end
        if value ~= nil then cm:set_saved_value(env.setting(def.id, 'value'), value) end
        cm:set_saved_value(env.setting(def.id, 'manual_enabled'), value ~= nil)
    end
    function api.cleanup(force)
        if not force and not dirty then return false end
        core:svr_save_bool('wh3pt_magic_pending', false)
        core:svr_save_bool('wh3pt_quick_enabled', false)
        core:svr_save_bool('wh3pt_quick_prepared', false)
        core:svr_save_bool('wh3pt_quick_fixed', false)
        local name = env.faction():name()
        for _, def in ipairs(env.catalog) do
            if def.manual_battle and not def.battle_setting then cm:remove_effect_bundle('wh3pt_' .. def.id, name) end
            if def.standby then cm:remove_effect_bundle('wh3pt_' .. def.standby.id, name) end
        end
        local errors = {}
        for _, def in ipairs(env.catalog) do
            if def.manual_battle and not def.battle_setting and env.read_model(def) then
                errors[#errors + 1] = def.label
            end
            if def.standby and env.read_model(def.standby) then errors[#errors + 1] = def.standby.label end
        end
        if env.buffs then pcall(function() env.buffs().collect() end) end
        dirty = false
        assert(#errors == 0, '战后加成未撤除：' .. table.concat(errors, '、'))
        return true
    end
    function api.migrate()
        for _, def in ipairs(env.catalog) do
            if def.manual_battle and cm:get_saved_value(env.setting(def.id, 'manual_enabled')) == nil then
                local active, value = false, nil
                if not def.battle_setting then active, value = env.read_model(def) end
                if active then cm:set_saved_value(env.setting(def.id, 'value'), env.validate(def, value)) end
                cm:set_saved_value(env.setting(def.id, 'manual_enabled'), active)
            end
        end
        api.cleanup(true)
    end
    -- Use this battle's participants, including reinforcements. Sally-outs and
    -- unfortified settlements have different battle types even when besieged.
    local function attacking_walled_settlement(name)
        local pb = cm:model():pending_battle()
        if not pb:siege_battle() or pb:battle_type() ~= 'settlement_standard' then return false end
        if pb:has_attacker() and pb:attacker():faction():name() == name then return true end
        local allies = pb:secondary_attackers()
        for i = 0, allies:num_items() - 1 do
            if allies:item_at(i):faction():name() == name then return true end
        end
        return false
    end
    local function battle_involves_player()
        if not cm or not cm.model or not cm.get_local_faction_name then return true end
        local ok, involved = pcall(function()
            local pb = cm:model():pending_battle()
            if not pb or (pb.is_null_interface and pb:is_null_interface()) then return true end
            local has_a = pb.has_attacker and pb:has_attacker()
            local has_d = pb.has_defender and pb:has_defender()
            if not has_a and not has_d then return true end
            local local_name = cm:get_local_faction_name(true)
            if has_a and pb:attacker():faction():name() == local_name then return true end
            if has_d and pb:defender():faction():name() == local_name then return true end
            if pb.secondary_attackers then
                local list = pb:secondary_attackers()
                for i = 0, list:num_items() - 1 do
                    if list:item_at(i):faction():name() == local_name then return true end
                end
            end
            if pb.secondary_defenders then
                local list = pb:secondary_defenders()
                for i = 0, list:num_items() - 1 do
                    if list:item_at(i):faction():name() == local_name then return true end
                end
            end
            return false
        end)
        return not ok or involved
    end
    -- A dormant roster is optional. Failure must not discard unrelated
    -- combat settings, or publish a battle switch without its hidden grants.
    local function prepare(f, def)
        local ok, err = pcall(function()
            env.apply_model(f, def, 1)
            local active, value = env.read_model(def)
            assert(active and value == 1, '军队技能准备回读失败')
        end)
        if not ok then
            cm:remove_effect_bundle('wh3pt_' .. def.id, f:name())
            log('army standby unavailable: ' .. tostring(err))
            assert(not env.read_model(def), '军队技能准备清理失败')
        end
        return ok
    end
    function api.begin(context)
        api.cleanup()
        -- Missing or unknown decision is a failure, never a manual-battle fallback.
        local autoresolved = context:is_autoresolved()
        assert(type(autoresolved) == 'boolean', '无法确认是否手动战斗')
        if autoresolved then
            if battle_involves_player() then log('autoresolve: no combat modifiers') end
            return
        end
        dirty = true
        local ok, result = pcall(function()
            local f, count = env.faction(), 0
            local settings = {magic=false, cooldown=false, silence=false, general=false, revive=0, vigour=false,
                vanguard='off'}
            for _, def in ipairs(env.catalog) do
                if def.manual_battle then
                    local active, value = api.read(def)
                    if active and def.id == 'vanguard' then
                        -- Omit our bundle for this battle only. A negative attribute
                        -- effect would also strip innate and externally granted Vanguard.
                        local checked, attacking = pcall(attacking_walled_settlement, f:name())
                        if not checked then log('vanguard: battle check failed, keeping preference: ' .. tostring(attacking)) end
                        active = not (checked and attacking)
                        settings.vanguard = active and 'applied' or 'skipped_assault'
                    end
                    if def.id == 'revive' and active then settings.revive = value end
                    if def.id == 'army_refresh' and active then
                        settings.quick = true
                        settings.fixed = def.charge_by_faction[f:name()] ~= nil
                    elseif def.standby and not active and battle_involves_player() then
                        settings.prepared = prepare(f, def.standby)
                    end
                    if def.id == 'vigour' then settings.vigour = active end
                    if def.battle_setting then
                        settings[def.battle_setting] = active
                    elseif active then
                        env.apply_model(f, def, value)
                        local actual_on, actual = env.read_model(def)
                        assert(actual_on and math.abs(actual-value) < .001, '手动战斗加成回读失败：' .. def.label)
                        count = count + 1
                    end
                end
            end
            core:svr_save_string('wh3pt_magic_owner', f:name())
            core:svr_save_bool('wh3pt_magic_enabled', settings.magic)
            core:svr_save_bool('wh3pt_cooldown_enabled', settings.cooldown)
            core:svr_save_bool('wh3pt_quick_enabled', settings.quick == true)
            core:svr_save_bool('wh3pt_quick_prepared', settings.prepared == true)
            core:svr_save_bool('wh3pt_quick_fixed', settings.fixed == true)
            core:svr_save_bool('wh3pt_silence_enabled', settings.silence)
            core:svr_save_bool('wh3pt_general_enabled', settings.general)
            core:svr_save_bool('wh3pt_vigour_enabled', settings.vigour)
            core:svr_save_string('wh3pt_vanguard_status', settings.vanguard)
            core:svr_save_string('wh3pt_revive_level', tostring(settings.revive))
            if env.buffs then env.buffs().publish() end
            -- Commit last; consumed once by the next battle Lua session.
            core:svr_save_bool('wh3pt_magic_pending', true)
            return count
        end)
        if not ok then
            core:svr_save_bool('wh3pt_buff_changed', false)
            pcall(api.cleanup, true)
            error(result)
        end
        log('manual battle: applied ' .. result .. ' modifiers')
    end
    function api.start()
        core:remove_listener('wh3pt_manual_begin')
        core:add_listener('wh3pt_manual_begin', 'BattleBeingFought', true,
            function(c) env.guard(function() api.begin(c) end) end, true)
        for _, event in ipairs({'BattleCompleted', 'BattleConflictFinished', 'PendingBattle'}) do
            local key = 'wh3pt_manual_' .. event
            core:remove_listener(key)
            core:add_listener(key, event, function() return dirty end, function()
                env.guard(function() if api.cleanup() then log(event .. ': cleared combat modifiers') end end)
            end, true)
        end
    end
    return api
end
