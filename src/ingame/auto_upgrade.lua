-- Upgrade only what a click on the native card would upgrade. The game's own slot
-- checks decide, read the way the building browser reads them, and the documented
-- script call queues the construction, so cost, build time and requirements stay
-- native. Settlements only: horde armies are left alone.
local function create_auto_upgrade(env)
    local api, enabled, active, generation, reserve = {}, false, false, 0, 0
    local ATTEMPTS = 5
    -- Every run is written down: a turn start passes unseen, and a battle empties
    -- lua_mod_log.txt before anyone can read it.
    local trace = env.journal and env.journal('wh3pt_upgrade.log', 1024 * 1024)
    local function log(text)
        (ModLog or out)('[WH3PT upgrade] ' .. text)
        if trace then trace(text) end
    end
    -- Everything is read from the settlement. Arguments resolve against that root, not
    -- against the object they are passed to, so `this` is the settlement and a slot
    -- argument has to spell out its whole path.
    -- A path the game cannot follow comes back as no value at all, which tostring refuses:
    -- the brackets make it one nil.
    local function ask(cqi, expression)
        return (common.get_context_value('CcoCampaignSettlement', cqi, expression))
    end
    -- An unreadable value fails the comparison, which leaves the building alone.
    local function all(cqi, prefix, names, wanted)
        for _, name in ipairs(names) do
            if ask(cqi, prefix .. name) ~= wanted then return false end
        end
        return true
    end
    local function settlement_open(cqi)
        return ask(cqi, 'IsPlayerOwned') == true and all(cqi, '', {'IsUnderSiege', 'IsAbandoning'}, false)
    end
    -- The native upgrade arrow (settlement_building_slot.twui.xml) shows on
    -- `CanUpgrade && (LifecycleStateContext == false || IsEmpty)`. On top of that, only
    -- built slots of the player with no work under way; lifecycle buildings (Nurgle)
    -- advance on their own. Returns the first check that fails, for the log.
    local MUST, MUST_NOT = {'CanUpgrade', 'IsPlayerFaction'},
        {'IsEmpty', 'IsBuildingNew', 'IsUpgrading', 'IsConverting', 'IsRepairing', 'IsDismantling', 'CanRepair'}
    local function slot_check(cqi, slot)
        for _, name in ipairs(MUST) do
            if ask(cqi, slot .. '.' .. name) ~= true then return name end
        end
        for _, name in ipairs(MUST_NOT) do
            if ask(cqi, slot .. '.' .. name) ~= false then return name end
        end
        if ask(cqi, slot .. '.LifecycleStateContext == false') ~= true
            and ask(cqi, 'IsContextValid(' .. slot .. '.LifecycleStateContext)') ~= false then
            return 'LifecycleStateContext'
        end
    end
    local function slot_free(cqi, slot) return slot_check(cqi, slot) == nil end
    -- Every check's raw value for a few refused slots, the ones the arrow skips included,
    -- so a check that never passes in the game shows itself in one turn.
    local PROBE = {'CanUpgrade', 'IsActive', 'IsPlayerFaction', 'IsRegionSlot', 'IsEmpty', 'IsBuildingNew',
        'IsUpgrading', 'IsConverting', 'IsRepairing', 'IsDismantling', 'CanRepair', 'CanConvert',
        'LifecycleStateContext == false', 'BuildingContext.BuildingLevelRecordContext.Key',
        'BuildingContext.BuildingLevelRecordContext.UpgradesList.Size'}
    local function probe(cqi, slot)
        local parts = {}
        for _, name in ipairs(PROBE) do parts[#parts + 1] = name .. '=' .. tostring(ask(cqi, slot .. '.' .. name)) end
        log('slot ' .. tostring(cqi) .. ' ' .. slot .. ': ' .. table.concat(parts, ' '))
    end
    local function describe(counts)
        local parts = {}
        for name, count in pairs(counts) do parts[#parts + 1] = {name = name, count = count} end
        table.sort(parts, function(a, b) if a.count ~= b.count then return a.count > b.count end return a.name < b.name end)
        for i, part in ipairs(parts) do parts[i] = part.name .. '=' .. part.count end
        return table.concat(parts, ' ')
    end
    -- Direct upgrades this settlement could ever build. A branch that is only locked by
    -- a technology for now is still the player's choice, so it counts. Returns the path
    -- and key of the one option, provided it is also what the native list offers first.
    local function only_option(cqi, slot)
        local upgrades = slot .. '.BuildingContext.BuildingLevelRecordContext.UpgradesList'
        local count, level = ask(cqi, upgrades .. '.Size'), nil
        if type(count) ~= 'number' then return nil end
        for i = 0, count - 1 do
            local option = upgrades .. '.At(' .. i .. ')'
            if ask(cqi, 'BuildingCanEverBeBuilt(' .. option .. ', ' .. slot .. ')') == true then
                if level then return nil end
                level = option
            end
        end
        if not level then return nil end
        local key = ask(cqi, level .. '.Key')
        if type(key) == 'string' and key ~= '' and ask(cqi, slot .. '.PossibleUpgradeList(true).FirstContext.Key') == key then
            return level, key
        end
    end
    local function candidates()
        local regions, found = env.faction():region_list(), {}
        local seen = {regions = regions:num_items(), settlements = 0, slots = 0, why = {}, probed = 0}
        for i = 0, regions:num_items() - 1 do
            local region = regions:item_at(i)
            local cqi = region:cqi()
            if settlement_open(cqi) then
                seen.settlements = seen.settlements + 1
                local count = ask(cqi, 'BuildingSlotList.Size')
                assert(type(count) == 'number', '建筑格子读取失败')
                for index = 0, count - 1 do
                    local slot = 'BuildingSlotList.At(' .. index .. ')'
                    local why = slot_check(cqi, slot)
                    if not why then
                        seen.slots = seen.slots + 1
                        local level, key = only_option(cqi, slot)
                        if level then
                            local rname = region.name and region:name() or nil
                            found[#found + 1] = {cqi = cqi, region = (not rname) and region or nil,
                                region_name = rname, index = index, slot = slot,
                                level = level, key = key, built = ask(cqi, slot .. '.BuildingContext.BuildingLevelRecordContext.Key')}
                        else
                            why = 'options'
                        end
                    elseif why ~= 'IsEmpty' and seen.probed < 3 then
                        seen.probed = seen.probed + 1
                        probe(cqi, slot)
                    end
                    if why then seen.why[why] = (seen.why[why] or 0) + 1 end
                end
            end
        end
        return found, seen
    end
    -- Asked right before the command: the upgrade before it has already been paid for
    -- and may have used up a province's building cap. Names the first condition that
    -- fails, the same ones the building browser shows.
    local function blocker(item)
        if env.permits and not env.permits(item.key) then return 'TownTiersOff' end
        local cqi, argument, level = item.cqi, '(' .. item.slot .. ')', item.level .. '.'
        if not settlement_open(cqi) then return 'settlement' end
        if not slot_free(cqi, item.slot) then return 'slot' end
        if select(2, only_option(cqi, item.slot)) ~= item.key then return 'options' end
        for _, name in ipairs({'IsActiveForBuildingBrowser' .. argument, 'CanBuildInCurrentSlot' .. argument,
                'HasEnoughDevelopmentPoints(this)', 'CanAfford(this)', 'CanAffordResourceCostForSlot' .. argument}) do
            if ask(cqi, level .. name) ~= true then return name end
        end
        if reserve > 0 then
            local cost = ask(cqi, level .. 'CreateCost(this)')
            if type(cost) ~= 'number' then return 'CreateCost(this)' end
            if cost > 0 and env.faction():treasury() - cost < reserve then return 'ReserveGold' end
        end
        for _, name in ipairs({'IsEpisodicRestricted' .. argument, 'DoesBuildingExceedCap' .. argument,
                'IsLockedByLevel' .. argument, 'IsLockedByAnyTech'}) do
            if ask(cqi, level .. name) ~= false then return name end
        end
    end
    -- The script call takes the slot itself. The settlement's slot list is the one the
    -- context counts in, but the building standing there has to agree before anything
    -- is queued; failing that, the one slot holding that building.
    local function script_slot(item)
        local reg = (item.region_name and cm.get_region and cm:get_region(item.region_name)) or item.region
        if not reg or (reg.is_null_interface and reg:is_null_interface()) then return nil end
        local slots = reg:slot_list()
        local function holds(slot)
            return slot and not slot:is_null_interface() and slot:has_building() and slot:building():name() == item.built
        end
        if item.index < slots:num_items() and holds(slots:item_at(item.index)) then return slots:item_at(item.index) end
        local found
        for i = 0, slots:num_items() - 1 do
            if holds(slots:item_at(i)) then
                if found then return nil end
                found = slots:item_at(i)
            end
        end
        return found
    end
    -- A zero-turn construction finishes at once and never reads as upgrading.
    local function started(item)
        return ask(item.cqi, item.slot .. '.IsUpgrading') == true
            or ask(item.cqi, item.slot .. '.BuildingContext.BuildingLevelRecordContext.Key') == item.key
    end
    local function finish(run)
        active = false
        local spent = run.treasury - env.faction():treasury()
        if next(run.seen.why) then log('slots left alone: ' .. describe(run.seen.why)) end
        log('run: ' .. run.seen.settlements .. ' of ' .. run.seen.regions .. ' settlements open, '
            .. run.seen.slots .. ' slots free, ' .. #run.items .. ' single upgrades; started ' .. run.done
            .. ', waiting ' .. run.blocked .. ', failed ' .. run.failed .. ', spent ' .. spent)
        if run.done + run.failed > 0 then
            local parts = {'建筑自动升级：已开始 ' .. run.done .. ' 项'}
            if spent > 0 then parts[1] = parts[1] .. '，花费 ' .. spent .. ' 金' end
            if run.blocked > 0 then parts[#parts + 1] = run.blocked .. ' 项暂不满足条件' end
            if run.failed > 0 then parts[#parts + 1] = run.failed .. ' 项未生效，详见 wh3pt_upgrade.log' end
            env.message(table.concat(parts, '；'), run.failed > 0)
            env.render()
        elseif run.announce then
            local floor_note = reserve > 0 and ('（保留底线 ' .. tostring(reserve) .. ' 金）') or ''
            env.message('建筑自动升级已开' .. floor_note .. '：' .. (run.blocked > 0 and (run.blocked .. ' 项暂不满足条件') or '当前没有符合条件的建筑'))
        end
    end
    local step
    -- Issued one at a time: the call only queues, so a second one sent now would
    -- still be judged against the money the first is about to spend.
    local function await(run, item, tries)
        env.callback(function()
            if run.token ~= generation then return end
            local ok = env.guard(function()
                if started(item) then
                    run.done = run.done + 1
                    log('started: ' .. item.key .. ' in ' .. tostring(item.cqi) .. ' ' .. item.slot)
                elseif tries > 1 then
                    return await(run, item, tries - 1)
                else
                    run.failed = run.failed + 1
                    log('no construction started: ' .. item.key .. ' in ' .. tostring(item.cqi) .. ' ' .. item.slot)
                end
                step(run)
            end)
            if not ok then active = false end
        end, 0.1)
    end
    step = function(run)
        while run.next <= #run.items do
            local item = run.items[run.next]
            run.next = run.next + 1
            local reason = blocker(item)
            local slot = not reason and script_slot(item) or nil
            if reason then
                run.blocked = run.blocked + 1
                log('waits: ' .. item.key .. ' in ' .. tostring(item.cqi) .. ' ' .. item.slot .. ', ' .. reason)
            elseif not slot then
                run.failed = run.failed + 1
                log('no script slot holds ' .. tostring(item.built) .. ' in ' .. tostring(item.cqi) .. ' ' .. item.slot)
            else
                local ok, err = pcall(function() cm:add_building_to_settlement_queue(slot, item.key) end)
                if ok then
                    log('queued: ' .. item.key .. ' in ' .. tostring(item.cqi) .. ' ' .. item.slot)
                    return await(run, item, ATTEMPTS)
                end
                run.failed = run.failed + 1
                log('queue refused ' .. item.key .. ': ' .. tostring(err))
            end
        end
        finish(run)
    end
    function api.enabled() return enabled end
    function api.reserve() return reserve end
    function api.set_reserve(value, quiet)
        env.faction()
        assert(type(value) == 'number' and value >= 0 and value <= 10000000 and value % 1 == 0,
            '保留存款须为 0～10000000 的整数')
        reserve = value
        cm:set_saved_value(env.setting('auto_upgrade', 'reserve'), reserve)
        cm:clear_saved_value(env.setting('auto_upgrade', 'profile_input'))
        if not quiet then
            env.message(reserve > 0
                and ('建筑自动升级：保留存款底线已设为 ' .. tostring(reserve) .. ' 金')
                or '建筑自动升级：已取消保留存款限制')
            if enabled and cm:is_local_players_turn(true) and not active then api.check(false) end
        end
    end
    function api.check(announce)
        -- Commands only reach the game on the player's own turn.
        if not enabled or active or not cm:is_local_players_turn(true) then return end
        local items, seen = candidates()
        generation = generation + 1
        local run = {token = generation, items = items, seen = seen, next = 1, done = 0, blocked = 0, failed = 0,
            treasury = env.faction():treasury(), announce = announce}
        active = true
        if not env.guard(function() step(run) end) then active = false end
    end
    function api.toggle(value)
        env.faction()
        enabled = value == nil and not enabled or value == true
        cm:set_saved_value(env.setting('auto_upgrade', 'enabled'), enabled)
        generation, active = generation + 1, false
        local floor_note = reserve > 0 and ('（保留底线 ' .. tostring(reserve) .. ' 金）') or ''
        env.message(enabled and ('建筑自动升级已开' .. floor_note .. '：每回合开始检查一次') or '建筑自动升级已关闭；已开始的建造不受影响')
        -- A click means now. An explicit value is an undo, which only restores the switch.
        if enabled and value == nil then api.check(true) end
    end
    function api.reset()
        generation, active = generation + 1, false
        enabled = cm:get_saved_value(env.setting('auto_upgrade', 'enabled')) == true
        local saved_reserve = cm:get_saved_value(env.setting('auto_upgrade', 'reserve'))
        reserve = (type(saved_reserve) == 'number' and saved_reserve >= 0 and saved_reserve <= 10000000
            and saved_reserve % 1 == 0) and saved_reserve or 0
    end
    core:remove_listener('wh3pt_auto_upgrade_turn')
    core:add_listener('wh3pt_auto_upgrade_turn', 'FactionTurnStart', function(c)
        if not enabled then return false end
        local f = c:faction()
        return f and (not f.is_null_interface or not f:is_null_interface())
            and (not f.is_human or f:is_human())
    end, function(c)
        env.guard(function()
            local f = c:faction()
            if enabled and f and (not f.is_human or f:is_human()) and f:name() == env.faction():name() then
                -- Let finished buildings and the new income land first.
                env.callback(function() env.guard(function() api.check() end) end, 0.5)
            end
        end)
    end, true)
    api.reset()
    return api
end
