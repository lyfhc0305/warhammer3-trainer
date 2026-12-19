-- Battle commander, the part that deals with the engine. Every tick it reads the field,
-- hands it to the tactics (general_tactics.lua) to decide what every managed unit does,
-- gives the orders and casts the spells. Control goes straight back after each order, so
-- units stay on the player's cards and an order from the player simply wins for a while.
-- Walled sieges and the 原生 doctrine hand the units to the game's own AI planner instead.
local GENERAL_TUNE = {
    tick = 500,             -- ms between looks at the field
    order_gap = 2500,       -- a unit is not re-ordered sooner than this unless it is idle
    orders_per_tick = 14,   -- spreads the orders of a huge battle over a few ticks
    caster_gap = 3000,      -- ms between two casts of one unit
    mark_time = 12000,      -- a target just buffed or hexed is left alone this long
    winds_window = 12000,   -- what was spent this long ago no longer counts against the budget
    winds_floor = 12,       -- winds that may always be spent per window
    winds_share = .4,       -- or this share of what the army has, if more
    winds_spare = 20,       -- single target spells go on ordinary units above this
    winds_overcast = 40,    -- overcasts are preferred from here
    player_pause = 15000,   -- an order from the player holds this long
    fail_limit = 3,         -- ticks in a row that may fail before the commander stands down
    echo_wait = 600,        -- an order of ours not reported back by now never will be
    refused_gap = 30000,    -- an ability the engine refused is left alone this long
    planner_reorder = 20000,-- ms between refreshing native ai_unit_planner directives
    watch_window = 30000,   -- in a siege on the planner, a unit is judged over this long
    stall_move = 15,        -- moving less than this, with no kill and no shot, is standing about
    stray_gain = 60,        -- getting this much further from the nearest enemy is walking away
    stray_far = 150,        -- unless it is still closer than this
    nudge_time = 45000,     -- how long a unit taken from the planner is kept before it goes back
    nudge_check = 15000,    -- abort a walled-siege nudge early if stuck for this long
    nudge_progress = 15,    -- metres a nudged unit must have moved by nudge_check (a way round a wall counts)
}
-- What the ability bar of a unit can fire right now, as one comma separated string.
local GENERAL_READY = 'BattleAbilityList.Filter(CanCurrentlyPerform).JoinString(SetupAbilityContext.RecordKey, ",")'
local GENERAL_JOURNAL = {
    every = 5000,               -- ms between two pictures of the whole field
    limit = 20 * 1024 * 1024,   -- a file past this is started over by the next battle
}

-- lua_mod_log.txt is emptied by the first ModLog of every new script environment, so all a
-- battle wrote there is gone once the campaign is back. The commander keeps its own record:
-- one event per line, tab separated, written out every tick so a crash does not take it along.
local function new_general_journal(name)
    local journal, lines, checked = {}, {}, false
    function journal.add(time, event, ...)
        local parts = {string.format('%d', time), event}
        for i = 1, select('#', ...), 2 do
            local key, value = select(i, ...)
            if value ~= nil then
                parts[#parts + 1] = key .. '=' .. string.gsub(tostring(value), '%s+', ' ')
            end
        end
        lines[#lines + 1] = table.concat(parts, '\t')
    end
    function journal.save()
        if #lines == 0 then return end
        local text, how = table.concat(lines, '\n') .. '\n', 'a'
        lines = {}
        if not checked then
            checked = true
            local old = io.open(name, 'r')
            if old then
                if old:seek('end') > GENERAL_JOURNAL.limit then how = 'w' end
                old:close()
            end
        end
        local file = io.open(name, how)
        if file then
            file:write(text)
            file:close()
        end
    end
    return journal
end

local function general_bits(flags, value)
    return flags % (value * 2) >= value
end

-- Current range already includes any effects exposed by the battle API.
-- The database is a reference for recognizing an advantage, never an
-- extra multiplier. Temporary changes must also work in both directions.
local function general_refresh_profile(p, u)
    local reach = u:missile_range() or 0
    local ammo = u:starting_ammo() or 0
    local disabled = u:has_attribute('shoot_disabled')
    -- Refresh the speed used to time charges and cover. Keep observed
    -- movement (pace) separate from the maximum speed the engine reports.
    local speed = u:fast_speed() or p.speed or 0
    p.walk = u:slow_speed() or p.walk or 0
    if reach == p.reach and ammo == p.start_ammo and disabled == p.no_shoot and speed == p.speed then return end
    p.speed = speed
    p.reach, p.start_ammo, p.no_shoot = reach, ammo, disabled
    if not p.nominal or p.nominal <= 0 then p.nominal = reach end
    p.has_ammo = ammo ~= 0 and reach > 0 and not disabled
    p.extended = p.has_ammo and reach > p.nominal * 1.02
    -- Mixed formations can carry both hybrid and melee flags. A few
    -- short-range throws are incidental and should not hold back the line.
    local sustained = p.hybrid and ammo>=4 and p.reach>=50
    p.can_shoot = p.has_ammo and not p.arty and (p.ranged or not p.melee or sustained)
    p.mobile_fire = p.can_shoot and (p.flanker or p.fly or p.large or (p.speed or 0) >= 7)
end

-- Static facts about one unit. The game's tables say what it is for and what it can do;
-- units a mod added after the build still work, from what the engine reports about them.
local function general_profile(u, data)
    local unit_key = u:type()
    local row = data.units and (data.units[unit_key] or data.units[string.gsub(unit_key, '^wh3pt_ror_', '')])
    local names = data.flags or {}
    local p = {key=unit_key}
    if row then
        for name, bit in pairs(names) do p[name] = general_bits(row[1], bit) end
        p.value, p.armour, p.vs_large, p.vs_inf, p.block = row[2], row[3], row[4], row[5], row[6]
        p.attack, p.defence, p.charge, p.hp = row[7], row[8], row[9], row[10]
        p.damage, p.ap_damage, p.interval, p.splash, p.morale = row[11], row[12], row[13], row[14], row[15]
        p.ranged_ap, p.ranged_large, p.ranged_inf = row[16], row[17], row[18]
        p.ranged_rate, p.engines, p.nominal, p.reload = row[19], row[20], row[21], row[22]
    else
        local class = u:unit_class()
        p.ranged = class == 'inf_mis' or class == 'cav_mis'
        p.flanker = class == 'cav_mis' or class == 'cav_shk' or class == 'cav_mel' or class == 'chariot'
        p.shock = class == 'cav_shk'
        p.anti_large = u:is_anti_cavalry_infantry() or u:is_pikemen()
        p.brace = p.anti_large
        p.mage = u:can_use_magic()
        p.large = u:is_cavalry() or u:is_chariot() or u:is_war_machine() or u:is_war_beasts()
        p.arty = u:is_artillery()
        p.armour, p.vs_large, p.vs_inf, p.block = 40, 0, 0, 0
    end
    if not p.value or p.value <= 0 then p.value = math.max(200, u:strategic_value() or 0) end
    p.lord = u:is_commanding_unit()
    p.initial = math.max(1, u:initial_number_of_men())
    p.single = p.initial == 1
    p.attack, p.defence, p.charge = p.attack or 30, p.defence or 30, p.charge or 15
    p.hp = p.hp and p.hp > 0 and p.hp or (p.single and 3000 or 70)
    p.damage, p.ap_damage = p.damage or 20, p.ap_damage or 8
    p.interval = p.interval and p.interval > 0 and p.interval or 4.5
    p.splash = p.splash or (p.single and 4 or 1)
    -- Runtime can_fly wins; table fly bit covers offline / missing-engine cases.
    p.fly = u:can_fly() or p.fly == true
    p.always_fly = u:has_attribute('always_flying')
    p.no_melee = u:has_attribute('melee_disabled')
    p.spear = p.anti_large or (p.brace and not p.large and not p.single and p.vs_large>=10)
    p.soft = p.mage and not p.melee
    p.fixed = u:is_fixed_artillery()
    p.skirmish = u:can_use_behaviour('skirmish')
    p.guard = u:can_use_behaviour('defend')
    p.fire_at_will = u:can_use_behaviour('fire_at_will')
    general_refresh_profile(p, u)
    return p
end

local function general_dist(a, b)
    local dx, dz = a.x - b.x, a.z - b.z
    return math.sqrt(dx * dx + dz * dz)
end

local function general_bearing(dx, dz)
    return math.deg(math.atan2(dx, dz)) % 360
end

-- Defined in general_tactics.lua, which the build appends after this file.
local new_general_tactics

local function new_general(manager, env)
    local T = GENERAL_TUNE
    local data = env.data or {}
    local api = {}
    local mode, doctrine = 'off', 'auto'
    local finished, pursuing, tactics = false, false, nil
    local statics, plans, manual, paused, controllers, adopted = {}, {}, {}, {}, {}, {}
    local locked, ours, starters, cast_at, marked, ready_at, used = {}, {}, {}, {}, {}, {}, {}
    local planner, planned, issuing, echoes = nil, {}, false, {}
    local failures, status, counts = 0, '未托管', {orders=0, casts=0}
    local attacker, begun = false, false
    local groups, owners, wings, split_checked, active_native = {}, {}, {}, false, nil
    local spending, refused, tracks = {}, {}, {}
    local watched, nudged, watch_failed = {}, {}, false
    local journal = env.journal_file and new_general_journal(env.journal_file)
    local journaling, pictured_at = false, nil
    local function now() return manager:time_elapsed_ms() end
    -- The record is never worth a failed tick, so nothing it does may fail upwards.
    local function jot(event, ...)
        if journaling then pcall(journal.add, now(), event, ...) end
    end
    local function save_journal()
        if journaling then pcall(journal.save) end
    end
    local function whole(value) return value and math.floor(value + .5) end
    local function log(text)
        if env.log then env.log(text) end
        jot('note', 'text', text)
    end
    local function alliance() return manager:get_player_alliance() end
    -- Scripted orders cannot use walls or siege equipment, so a walled siege goes to the
    -- planner whatever the doctrine. CA advises against planners in sieges; four walled
    -- sieges on it in November 2026 ran without a freeze or a crash. They were won on the
    -- trainer's bonuses, so they say nothing about how well the planner fights.
    local function walled() return env.walled and env.walled() or false end
    local function uses_planner()
        return not pursuing and (doctrine == 'native' or walled())
    end

    local function wanted(rec)
        local pick = manual[rec.id]
        if pick ~= nil then return pick end
        if mode == 'all' then return true end
        if mode == 'no_lord' then return not rec.s.lord end
        if mode == 'reinforcements' then return not starters[rec.id] end
        return false
    end
    -- Metres per second since the last look. is_moving_fast is no use for this: bowmen standing
    -- still report it for minutes on end.
    local function pace_of(id, x, z)
        local time, last = now(), tracks[id]
        if last and time <= last.at then return last.pace, last.vx, last.vz end
        local scale = last and 1000 / (time - last.at) or 0
        local vx, vz = last and (x-last.x)*scale or 0, last and (z-last.z)*scale or 0
        local pace = math.sqrt(vx*vx + vz*vz)
        tracks[id] = {x=x, z=z, at=time, pace=pace, vx=vx, vz=vz}
        return pace, vx, vz
    end
    local function read_unit(u, friend)
        local id = u:unique_ui_id()
        local s = statics[id]
        if not s or s.key~=u:type() then
            s = general_profile(u, data)
            statics[id] = s
        else
            general_refresh_profile(s, u)
        end
        -- Ammo can return through abilities. Keep the underlying weapon
        -- profile so a refilled hybrid can open fire again.
        s.shooter = s.can_shoot and u:ammo_left()~=0
        s.mobile_shooter = s.shooter and s.mobile_fire
        local p = u:position()
        local x, z = p:get_x(), p:get_z()
        local pace, vx, vz = pace_of(id, x, z)
        local strength = math.min(1, u:unary_hitpoints())
        return {id=id, u=u, s=s, x=x, z=z, men=u:number_of_men_alive(), strength=strength,
            facing=u:bearing(), worth=s.value * (.35 + .65 * strength), routing=u:is_routing(),
            fighting=u:is_in_melee(), flying=u:is_currently_flying(), shot_at=u:is_under_missile_attack(),
            wavering=u:is_wavering(), shattered=u:is_shattered(), pace=pace, vx=vx, vz=vz,
            near=9999, friend=friend}
    end
    -- Everything that is standing, on both sides, read once per tick.
    local function read_side(armies, friend, visible_to, unseen)
        local list = {}
        for a = 1, armies:count() do
            local army = armies:item(a)
            local units = army:units()
            for i = 1, units:count() do
                local u = units:item(i)
                if u:number_of_men_alive() > 0 and u:is_deployed() and not u:is_leaving_battle() then
                    if friend or (u:is_valid_target() and u:is_visible_to_alliance(visible_to)) then
                        local rec = read_unit(u, friend)
                        rec.player = friend and army:is_player_controlled()
                            and (ours[rec.id] or u:is_player_controlled())
                        if rec.player then ours[rec.id] = true end
                        list[#list + 1] = rec
                    elseif unseen then
                        unseen[#unseen + 1] = u:position()
                    end
                end
            end
        end
        return list
    end
    -- A valuable target need not be a viable line. Keep its bounty intact
    -- for focus fire, but discount badly depleted units on BOTH sides when
    -- deciding whether we can commit. A single entity retains its attacks.
    local function field_power(rec)
        local fraction = math.min(1, math.max(0, rec.strength) / .4)
        if rec.s.single then fraction = .35 + .65 * fraction end
        return rec.worth * fraction
    end
    local function read_field()
        local mine = alliance()
        local friends = read_side(mine:armies(), true, mine)
        local unseen = {}
        local enemies = read_side(manager:get_non_player_alliance():armies(), false, mine, unseen)
        local field = {friends=friends, enemies=enemies, managed={}, standing={}, by_id={}, infantry=0,
            fights=0, line_fights=0, under_fire=0, our_shots=0, their_shots=0, our_power=0, their_power=0,
            free_fire=env.free_fire and env.free_fire()}
        local cx, cz, count = 0, 0, 0
        for _, rec in ipairs(friends) do
            if not rec.routing then
                cx, cz, count = cx + rec.x, cz + rec.z, count + 1
                rec.power = field_power(rec)
                field.our_power = field.our_power + rec.power
                if rec.fighting then field.fights = field.fights + 1 end
                if rec.shot_at then field.under_fire = field.under_fire + 1 end
                if rec.s.shooter or (rec.s.arty and rec.u:ammo_left()~=0) then
                    field.our_shots = field.our_shots + rec.power
                elseif not rec.s.flanker and not rec.s.mage then
                    field.infantry = field.infantry + 1
                    if rec.fighting then field.line_fights = field.line_fights + 1 end
                end
            end
            if rec.player and wanted(rec) then field.managed[#field.managed + 1] = rec end
        end
        -- Standing enemies point the way; failing that the routed, or those out of sight.
        local ex, ez, seen = 0, 0, 0
        for _, e in ipairs(enemies) do
            field.by_id[e.id] = e
            if not e.routing then
                field.standing[#field.standing + 1] = e
                ex, ez, seen = ex + e.x, ez + e.z, seen + 1
                e.power = field_power(e)
                field.their_power = field.their_power + e.power
                if e.s.shooter or (e.s.arty and e.u:ammo_left()~=0) then field.their_shots = field.their_shots + e.power end
            end
        end
        if seen == 0 then
            for _, e in ipairs(enemies) do ex, ez, seen = ex + e.x, ez + e.z, seen + 1 end
        end
        if seen == 0 then
            for _, p in ipairs(unseen) do ex, ez, seen = ex + p:get_x(), ez + p:get_z(), seen + 1 end
        end
        if count == 0 then return field end
        field.cx, field.cz = cx / count, cz / count
        if seen == 0 then return field end
        field.ex, field.ez = ex / seen, ez / seen
        local ax, az = field.ex - field.cx, field.ez - field.cz
        local length = math.max(1, math.sqrt(ax * ax + az * az))
        field.ax, field.az = ax / length, az / length
        return field
    end

    -- Orders ------------------------------------------------------------------------
    local function controller(id, u)
        local uc = controllers[id]
        if not uc then
            uc = u:army():create_unit_controller()
            local ok, err = pcall(function() uc:add_units(u) end)
            if not ok then
                pcall(function() uc:release_control() end)
                pcall(function() uc:clear_all() end)
                error(err)
            end
            controllers[id] = uc
        end
        return uc
    end
    -- Control goes back even if the order fails. A unit in a locked group refuses
    -- controllers altogether, so it is left to the player for a while. An ability the engine
    -- refuses says nothing about the unit: only that ability is left alone.
    local function command(rec, fn, ability)
        issuing = true
        local ok, err = pcall(function() fn(controller(rec.id, rec.u)) end)
        local uc = controllers[rec.id]
        if uc then pcall(function() uc:release_control() end) end
        issuing = false
        if not ok then
            if ability and controllers[rec.id] then refused[rec.id .. ability.key] = now() + T.refused_gap
            else locked[rec.id] = now() + 10000 end
            log('order refused for ' .. tostring(rec.s.key) .. (ability and ' on ' .. ability.key or '')
                .. ': ' .. tostring(err))
        end
        return ok
    end
    -- Every order and ability comes back through the command handlers once, a moment later,
    -- just as the player's do. So they are counted out, and counted back in.
    local function forget_echoes()
        local time = now()
        while echoes[1] and time - echoes[1] > T.echo_wait do table.remove(echoes, 1) end
    end
    local function expect_echo()
        forget_echoes()
        echoes[#echoes + 1] = now()
    end
    local function ground(x, z) return v_to_ground(v(x, 0, z)) end
    local function give(uc, plan)
        if plan.kind == 'attack' then
            if plan.ranged ~= nil then uc:melee(not plan.ranged) end
            uc:attack_unit(plan.unit, true, plan.run)
        elseif plan.width then
            uc:goto_location_angle_width(ground(plan.x, plan.z), plan.facing, plan.width, plan.run)
        elseif plan.kind == 'move' then
            uc:goto_location(ground(plan.x, plan.z), plan.run)
        else
            uc:halt()
        end
    end
    local function same_order(a, b)
        if not a or a.kind ~= b.kind then return false end
        if a.kind == 'attack' then
            return a.target == b.target and a.ranged == b.ranged
                and (a.run == b.run or (a.run == true and b.run == false and not b.spent))
        end
        if a.run ~= b.run then return false end
        if a.kind == 'move' then return math.abs(a.x - b.x) + math.abs(a.z - b.z) < 10 end
        return true
    end
    local function order(rec, plan, field)
        local old, time = plans[rec.id], now()
        local idle = rec.u:is_idle()
        if same_order(old, plan) and not (idle and time - old.at >= T.order_gap) then return false end
        -- Something urgent may cut in once, not on every tick of a running retreat.
        local cut_in = (plan.urgent and not (old and old.urgent))
            or (old and old.regroup and not plan.regroup)
        if old and time - old.at < T.order_gap and not cut_in and not idle then return false end
        if field.orders >= field.order_limit then return false end
        field.orders = field.orders + 1
        plan.at = time
        plan.since = old and old.target == plan.target and old.since or time
        if old and old.kind=='attack' and plan.kind=='attack' and not old.ranged and not plan.ranged then
            if old.target==plan.target then plan.previous=old.previous
            else plan.previous=old.target end
        end
        if command(rec, function(uc) give(uc, plan) end) then
            plans[rec.id] = plan
            counts.orders = counts.orders + 1
            expect_echo()
            jot('order', 'unit', rec.id, 'key', rec.s.key, 'kind', plan.kind, 'target', plan.target, 'run', plan.run,
                'ranged', plan.ranged, 'urgent', plan.urgent, 'x', whole(plan.x), 'z', whole(plan.z),
                'formed', plan.width and true or nil)
            -- The script cannot read melee mode, so it has to remember setting it.
            if plan.ranged == false and adopted[rec.id] then adopted[rec.id].melee_set = true end
            return true
        end
        return false
    end
    local function attack(e, run, ranged)
        return {kind='attack', target=e.id, unit=e.u, run=run, ranged=ranged}
    end
    local function move(x, z, run, facing, width)
        return {kind='move', x=x, z=z, run=run, facing=facing, width=width}
    end
    -- Units that can also shoot have to be told to close in.
    local function melee_order(rec, e, run)
        local plan = attack(e, run)
        if rec.s.has_ammo then plan.ranged = false end
        return plan
    end
    local function hold_fire(rec, value)
        local record = adopted[rec.id]
        if not (rec.s.fire_at_will and record) then return end
        -- Already in the requested hold state. Releasing used to no-op here, so shooters that
        -- halted in range with FAW off (fair log: full quivers through contact) never opened up.
        if (record.holding or false) == value then
            if value or record.fire_at_will == false or rec.u:is_behaviour_active('fire_at_will') then return end
            if now() - (record.fire_at or -T.order_gap) < T.order_gap then return end
            record.fire_at = now()
            command(rec, function(uc) uc:fire_at_will(true) end)
            jot('fire', 'unit', rec.id, 'key', rec.s.key, 'hold', false)
            return
        end
        -- Not back and forth while a target drifts in and out of a friend's reach.
        if now() - (record.fire_at or -T.order_gap) < T.order_gap then return end
        record.holding, record.fire_at = value, now()
        command(rec, function(uc) uc:fire_at_will(not value and record.fire_at_will ~= false) end)
        jot('fire', 'unit', rec.id, 'key', rec.s.key, 'hold', value)
    end
    local function can_order(rec)
        local time = now()
        if (paused[rec.id] or 0) > time or (locked[rec.id] or 0) > time then return false end
        return rec.u:is_controllable() and not rec.routing and not rec.u:is_rampaging()
    end
    local function remember(rec)
        local record = adopted[rec.id]
        if not record then
            record = {u=rec.u}
            if rec.s.fire_at_will then record.fire_at_will = rec.u:is_behaviour_active('fire_at_will') end
            adopted[rec.id] = record
        end
        return record
    end
    local function adopt(rec)
        local record = remember(rec)
        if rec.s.shooter and not rec.s.mobile_shooter then
            if rec.s.guard and not record.defend_seen then
                record.defend_seen = true
                if not rec.u:is_behaviour_active('defend') then
                    record.defend_set = true
                    command(rec, function(uc) uc:change_behaviour_active('defend', true, false) end)
                end
            end
            if rec.s.skirmish and not record.skirmish_seen then
                record.skirmish_seen = true
                if rec.u:is_behaviour_active('skirmish') then
                    record.skirmish_cleared = true
                    command(rec, function(uc) uc:change_behaviour_active('skirmish', false, false) end)
                end
            end
        elseif rec.s.mobile_shooter and not rec.s.hybrid and rec.s.skirmish and not record.skirmish_seen then
            record.skirmish_seen = true
            if not rec.u:is_behaviour_active('skirmish') then
                record.skirmish_set = true
                command(rec, function(uc) uc:change_behaviour_active('skirmish', true, false) end)
            end
        end
    end

    -- Abilities ---------------------------------------------------------------------
    local function owned_abilities(rec)
        if rec.s.abilities and now() < (rec.s.abilities_at or 0) then return rec.s.abilities end
        local list = {}
        for _, key in pairs(rec.u:owned_non_passive_special_abilities()) do
            local row = data.abilities and data.abilities[key]
            if row then
                list[#list + 1] = {key=key, use=data.uses[row[1]], mask=row[2], range=row[3], area=row[4], mana=row[5],
                    recharge=row[6], uses=row[7], wind=row[8], time=row[9], danger=row[10], invalid=row[11] or 0,
                    spell_ground=row[12], overcast=string.match(key, '_upgraded$') ~= nil}
            end
        end
        rec.s.abilities, rec.s.abilities_at = list, now() + 10000
        -- A caster stands where its shortest attack spell reaches: the long ones reach anyway.
        local shortest, longest = nil, 0
        for _, ability in ipairs(list) do
            longest = math.max(longest, ability.range)
            local attack_spell = ability.use == 'nuke' or ability.use == 'hex' or ability.use == 'snipe'
                or ability.use == 'hex_shooters'
            if attack_spell and ability.range > 0 then shortest = math.min(shortest or ability.range, ability.range) end
        end
        rec.s.reach_spell = (shortest or longest) > 0 and math.max(80, shortest or longest) or nil
        return list
    end
    -- What the ability bar itself says. If that cannot be read, the tables and our own
    -- bookkeeping decide; a cast the engine refuses costs nothing.
    local function readable_ready(rec)
        if not (common and common.get_context_value) then return end
        local ok, text = pcall(common.get_context_value, 'CcoBattleUnit', tostring(rec.id), GENERAL_READY)
        if not ok or type(text) ~= 'string' then return end
        if text == '' then
            local ok_empty, empty = pcall(common.get_context_value, 'CcoBattleUnit', tostring(rec.id), 'BattleAbilityList.IsEmpty')
            if not ok_empty or empty ~= false then return end
            return {}
        end
        local set = {}
        for key in string.gmatch(text, '[^,]+') do set[key] = true end
        return set
    end
    -- Winds run out long before a battle does, so they are spent over time.
    local function affordable(ability, winds)
        if ability.mana > winds then return false end
        if ability.mana <= 0 or (env.free_winds and env.free_winds()) then return true end
        local spent, time = 0, now()
        for i = #spending, 1, -1 do
            if spending[i].at + T.winds_window < time then table.remove(spending, i)
            else spent = spent + spending[i].mana end
        end
        -- One big spell is always allowed: a budget must not rule out the expensive ones.
        return spent == 0 or spent + ability.mana <= math.max(T.winds_floor, winds * T.winds_share)
    end
    local function usable(rec, ability, ready, winds)
        local key = rec.id .. ability.key
        if (refused[key] or 0) > now() or not affordable(ability, winds) then return false end
        if ready then return ready[ability.key] == true end
        local inv = ability.invalid or 0
        if inv > 0 then
            if general_bits(inv, 1) and not rec.flying then return false end
            if general_bits(inv, 2) and rec.flying then return false end
            if general_bits(inv, 4) and rec.fighting then return false end
        end
        if (ready_at[key] or 0) > now() then return false end
        return ability.uses < 0 or (used[key] or 0) < ability.uses
    end
    local function cast_aim(rec, ability, target)
        local mask = ability.mask
        if mask == 0 then return 'self' end
        local friendly = target == rec or target.friend
        local bit = target == rec and 1 or friendly and 2 or 4
        local on_ground = mask >= 8
        if ability.spell_ground ~= nil then
            on_ground = general_bits(ability.spell_ground, friendly and 2 or 4)
        end
        if general_bits(mask, bit) and not (ability.use == 'summon' and on_ground) then
            if ability.spell_ground == nil or not target.u:has_attribute('shrouded') then return 'unit' end
        end
        if on_ground then return 'ground' end
    end
    local function available_target(rec, ability, target)
        return (marked[target.id .. ability.use] or 0) <= now() and cast_aim(rec, ability, target)
    end
    local function in_cast_range(rec, target, ability)
        return ability.range <= 0 or general_dist(rec, target) <= ability.range * .95
    end
    -- Mask 0 abilities need no target: they act around the caster.
    local function around_caster(rec, list, ability, wants)
        if not available_target(rec, ability, rec) then return end
        local radius = math.max(25, ability.area)
        for _, other in ipairs(list) do
            if not other.routing and general_dist(rec, other) <= radius and wants(other) then return rec end
        end
    end
    local function friend_target(rec, field, ability, wants)
        if ability.mask == 0 then return around_caster(rec, field.friends, ability, wants) end
        if ability.mask % 2 == 1 and wants(rec) and available_target(rec, ability, rec) then return rec end
        if ability.mask % 4 < 2 and ability.mask < 8 then return end
        local best, best_worth = nil, 0
        for _, friend in ipairs(field.friends) do
            if friend ~= rec and not friend.routing and friend.worth > best_worth and in_cast_range(rec, friend, ability)
                and wants(friend) and available_target(rec, ability, friend) then
                best, best_worth = friend, friend.worth
            end
        end
        return best
    end
    local function enemy_target(rec, field, ability, wants, score_of)
        if ability.mask == 0 then return around_caster(rec, field.standing, ability, wants) end
        if ability.mask % 8 < 4 and ability.mask < 8 then return end
        local best, best_score = nil, 0
        for _, e in ipairs(field.standing) do
            if in_cast_range(rec, e, ability) and wants(e) and available_target(rec, ability, e) then
                local score = score_of(e)
                if score > best_score then best, best_score = e, score end
            end
        end
        return best
    end
    -- The densest knot of enemies with none of ours inside the blast, or in its way.
    local function cluster_target(rec, field, ability)
        if ability.mask == 0 then return end
        local radius = math.max(18, ability.area)
        -- While there are several units to choose from a blast has to catch more than one.
        local wanted = #field.standing >= 4 and 2 or 1
        local best, best_score = nil, 0
        for _, e in ipairs(field.standing) do
            if e.near > ability.danger and in_cast_range(rec, e, ability) and available_target(rec, ability, e) then
                local score, caught = 0, 0
                for _, other in ipairs(field.standing) do
                    if general_dist(e, other) <= radius + 12 then score, caught = score + other.worth, caught + 1 end
                end
                if caught >= wanted and score > best_score then best, best_score = e, score end
            end
        end
        return best
    end
    -- Abilities a unit uses for itself still have to be aimed the way the tables say.
    local function nearest_target(rec, field, ability, check_mark)
        local function allowed(e)
            return e and in_cast_range(rec, e, ability) and cast_aim(rec, ability, e)
                and (not check_mark or (marked[e.id .. ability.use] or 0) <= now())
        end
        if allowed(rec.nearest) then return rec.nearest end
        local best, distance
        for _, e in ipairs(field.standing) do
            local d = general_dist(rec, e)
            if (not distance or d < distance) and allowed(e) then best, distance = e, d end
        end
        return best
    end
    local function own_target(rec, field, ability)
        if ability.mask == 0 or ability.mask % 2 == 1 then
            if available_target(rec, ability, rec) then return rec end
            return
        end
        if ability.mask % 8 >= 4 or ability.mask >= 8 then return nearest_target(rec, field, ability, true) end
    end
    local function worth_of(e) return e.worth end
    local function fighting(rec) return rec.fighting end
    local choose = {}
    function choose.heal(rec, field, ability)
        return friend_target(rec, field, ability, function(f) return f.strength < .6 end)
    end
    function choose.ammo(rec, field, ability)
        return friend_target(rec, field, ability, function(f)
            return f.s.has_ammo and f.u:starting_ammo() > 0 and f.u:ammo_left() / f.u:starting_ammo() < .3
        end)
    end
    function choose.rally(rec, field, ability)
        return friend_target(rec, field, ability, function(f) return f.wavering end)
    end
    function choose.shooters(rec, field, ability)
        return friend_target(rec, field, ability, function(f)
            return f.s.shooter and not f.fighting and f.nearest_dist and f.nearest_dist < f.s.reach
        end)
    end
    function choose.cover(rec, field, ability)
        return friend_target(rec, field, ability, function(f) return f.shot_at end)
    end
    function choose.self(rec, field, ability)
        if rec.fighting or (rec.nearest_dist or 9999) < 30 then return own_target(rec, field, ability) end
    end
    function choose.bless(rec, field, ability)
        return friend_target(rec, field, ability, fighting)
    end
    function choose.panic(rec, field, ability)
        if rec.fighting and rec.strength < .5 then return own_target(rec, field, ability) end
    end
    function choose.hex_shooters(rec, field, ability)
        return enemy_target(rec, field, ability, function(e) return e.s.shooter end, worth_of)
    end
    function choose.hex(rec, field, ability)
        return enemy_target(rec, field, ability, function(e)
            return e.fighting or (e.s.large and e.near < 100)
        end, worth_of)
    end
    function choose.burst(rec, field, ability)
        local radius, count = math.max(15, ability.area), 0
        if ability.danger and ability.danger > 0 then
            for _, a in ipairs(field.friends) do
                if a.id ~= rec.id and not a.routing and general_dist(rec, a) < ability.danger then
                    return
                end
            end
        end
        for _, e in ipairs(field.standing) do
            if general_dist(rec, e) <= radius then count = count + 1 end
        end
        if count >= 2 or (count == 1 and rec.fighting) then return own_target(rec, field, ability) end
    end
    function choose.snipe(rec, field, ability)
        -- Heroes and monsters first; anything else only when the winds can bear it.
        return enemy_target(rec, field, ability, function(e)
            return e.s.single or e.s.high or ability.mana == 0 or field.winds >= T.winds_spare
        end, function(e) return e.worth * ((e.s.single or e.s.high) and 2 or 1) end)
    end
    function choose.nuke(rec, field, ability)
        return cluster_target(rec, field, ability)
    end
    function choose.always(rec, field, ability)
        if (rec.nearest_dist or 9999) < 200 then return own_target(rec, field, ability) end
    end
    function choose.summon(rec, field, ability)
        return nearest_target(rec, field, ability, false)
    end

    -- Compare actionable ability/target pairs across all casters. Scores
    -- represent relative benefits. A low priority never disqualifies a use.
    local benefits={heal=9,panic=8,rally=8,burst=6,hex=4.5,bless=4,nuke=4,snipe=3.8,
        summon=3.6,hex_shooters=3.5,shooters=3.4,cover=3.1,self=3,ammo=3,always=2}
    local function utility(a,target,winds,field)
        local score=benefits[a.use] or 1
        if a.use=='heal' then score=score*(1.8-target.strength) end
        if a.use=='rally' and target.s.lord then score=score*1.5 end
        if a.use=='nuke' then
            local affected=0
            for _,e in ipairs(field.standing) do
                if general_dist(target,e)<=math.max(18,a.area)+12 then affected=affected+1 end
            end
            score=score*math.min(2.1,.8+.35*affected)
        end
        if target.threatens_support or target.wavering or target.s.lord then score=score*1.25 end
        score=score*(.8+math.min(.6,target.worth/3000))
        if a.mana>0 then score=score/(1+.65*a.mana/math.max(1,winds)) end
        if a.overcast then score=score*(winds>=T.winds_overcast and 1.35 or .6) end
        return score
    end
    local function cast(rec, ability, target)
        local aim = cast_aim(rec, ability, target)
        if not aim then return false end
        local x, z = target.x, target.z
        if ability.use == 'summon' and aim == 'ground' then
            -- Summons need room, and the enemy's feet have none.
            local spread = math.max(1, general_dist(rec, target))
            x, z = x + (rec.x - x) / spread * 25, z + (rec.z - z) / spread * 25
        end
        local bearing = general_bearing(target.x - rec.x, target.z - rec.z)
        -- What the engine is actually given; the chosen target is only where to aim from.
        return command(rec, function(uc)
            if aim == 'unit' then
                uc:perform_special_ability(ability.key, target.u)
            elseif aim == 'ground' then
                uc:perform_special_ability_ground(ability.key, ground(x, z), bearing, 0)
            else
                -- The docs call the target optional, the engine does not: CA passes the caster.
                uc:perform_special_ability(ability.key, rec.u)
            end
        end, ability), aim
    end
    local function note_cast(rec, ability, target)
        local time, key = now(), rec.id .. ability.key
        expect_echo()
        cast_at[rec.id] = time
        ready_at[key] = time + (env.free_cooldowns and env.free_cooldowns() and 0 or ability.recharge * 1000)
        used[key] = (used[key] or 0) + 1
        marked[target.id .. ability.use] = time + math.max(T.mark_time, ability.time * 1000)
        -- Any order during the wind up could cost the spell.
        if ability.wind > 0 then locked[rec.id] = time + ability.wind * 1000 end
        if ability.mana > 0 then spending[#spending + 1] = {at=time, mana=ability.mana} end
        counts.casts = counts.casts + 1
    end
    -- A spell would stop it where it stands, and that is the one place it is trying to leave.
    local function getting_away(rec)
        local old = plans[rec.id]
        return old and old.urgent and old.kind == 'move' and not rec.u:is_idle()
    end

    local function cast_abilities(field)
        if not field.ax then return end
        local time,pool=now(),{}
        for _,r in ipairs(field.managed) do
            if (cast_at[r.id] or -T.caster_gap)+T.caster_gap<=time and can_order(r) and not getting_away(r) then
                local list=owned_abilities(r)
                if #list>0 then
                    local winds,ready=r.u:army():winds_of_magic_current(),readable_ready(r)
                    field.winds=winds
                    for _,a in ipairs(list) do
                        if choose[a.use] and (not a.overcast or winds>=30) and usable(r,a,ready,winds) then
                            local target=choose[a.use](r,field,a)
                            if target then
                                pool[#pool+1]={r=r,a=a,target=target,winds=winds,bar=ready~=nil,
                                    score=utility(a,target,winds,field)}
                            end
                        end
                    end
                end
            end
        end
        table.sort(pool,function(a,b)
            if a.score~=b.score then return a.score>b.score end
            if a.r.id~=b.r.id then return a.r.id<b.r.id end
            return a.a.key<b.a.key
        end)
        -- One successful cast per tick. A rejected order does not spend winds
        -- or prevent an alternative ability from the same formation.
        for _,p in ipairs(pool) do
            if can_order(p.r) then
                local ok,aim=cast(p.r,p.a,p.target)
                if ok then
                    note_cast(p.r,p.a,p.target)
                    jot('cast','unit',p.r.id,'key',p.r.s.key,'ability',p.a.key,'target',p.target.id,
                        'aim',aim,'winds',whole(p.winds),'score',string.format('%.2f',p.score),'bar_read',p.bar)
                    return
                end
            end
        end
    end

    -- The game's own AI -------------------------------------------------------------
    -- Control first, then the planner: the order CA's own planner lets go of a unit in.
    local function drop_controller(id)
        local uc = controllers[id]
        if uc then
            pcall(function() if uc.clear_all then uc:clear_all() end end)
            controllers[id] = nil
        end
    end
    local function leave_planner(id, live_u)
        local u = live_u or planned[id]
        if live_u then
            pcall(function() controller(id, u):release_control() end)
            pcall(function() owners[id]:remove_units(u) end)
        end
        planned[id], owners[id] = nil, nil
    end
    local function release_unit(id, live_u)
        local record = adopted[id]
        adopted[id], plans[id], nudged[id], watched[id] = nil, nil, nil, nil
        tactics.forget(id)
        if planned[id] then leave_planner(id, live_u) end
        if not record or not live_u then
            drop_controller(id)
            return
        end
        pcall(function()
            local uc = controller(id, live_u)
            if record.holding then uc:fire_at_will(record.fire_at_will ~= false) end
            if record.defend_set then uc:change_behaviour_active('defend', false, false) end
            if record.skirmish_set then uc:change_behaviour_active('skirmish', false, false) end
            if record.skirmish_cleared then uc:change_behaviour_active('skirmish', true, false) end
            if record.melee_set then uc:melee(false) end
            uc:release_control()
        end)
        drop_controller(id)
    end
    -- A planner has a single objective. Keep two independent assault groups
    -- when the army is spread across the wall. Never mix native-only units
    -- into a handle with a scripted objective. Reuse handles on mode changes.
    local function direct_group(group, members, field, added, claimed)
        if #members==0 then group.mode,group.target=nil,nil;return end
        local handle,time=group.handle,now()
        local function supports(name)
            local ok,fn=pcall(function() return handle[name] end)
            return ok and type(fn)=='function'
        end
        if not attacker then
            if field.cx and supports('defend_position') and
                (added or group.mode~='defend' or time-group.at>=T.planner_reorder) then
                if pcall(function() handle:defend_position(ground(field.cx,field.cz),120) end) then
                    group.mode,group.target,group.at='defend',nil,time
                    jot('planner_order','mode','defend')
                end
            end
            return
        end
        local kept=field.by_id[group.target]
        if not added and group.mode=='attack' and kept and not kept.routing and time-group.at<T.planner_reorder then
            claimed[kept.id]=true
            return
        end
        local best,cost=nil,1e9
        for _,e in ipairs(field.standing) do
            local closest,total=1e9,0
            for _,r in ipairs(members) do
                local d=general_dist(r,e)
                closest,total=math.min(closest,d),total+d
            end
            local approach=closest
            if #members>=4 then approach=.6*closest+.4*total/#members end
            if e.s.arty or (e.s.shooter and e.u:ammo_left()~=0) then approach=approach*.84 end
            if claimed[e.id] then approach=approach*1.4+60 end
            if e==kept then approach=approach*.85 end
            if approach<cost then best,cost=e,approach end
        end
        if best and supports('attack_unit') then
            if pcall(function() handle:attack_unit(best.u) end) then
                group.mode,group.target,group.at='attack',best.id,time
                claimed[best.id]=true
                jot('planner_order','mode','attack','group',group.index,'target',best.id)
            end
        elseif not best and field.ex and group.mode~='move' and supports('move_to_position') then
            if pcall(function() handle:move_to_position(ground(field.ex,field.ez)) end) then
                group.mode,group.target,group.at='move',nil,time
                jot('planner_order','mode','move','group',group.index)
            end
        end
    end

    local function sync_native(field)
        local native=doctrine=='native'
        if active_native~=native then
            local live={}
            for _,r in ipairs(field.friends) do live[r.id]=r.u end
            for id in pairs(planned) do leave_planner(id,live[id]) end
            active_native=native
            watched,nudged={},{}
        end
        local primary=native and 3 or 1
        if not groups[primary] then
            groups[primary]={handle=alliance():create_ai_unit_planner(),index=primary,at=-60000}
        end
        planner=groups[primary].handle
        if not native and attacker and #field.managed>=8 and field.ax and not split_checked then
            local left,right=0,0
            for _,r in ipairs(field.managed) do
                local offset=(r.x-field.cx)*field.az-(r.z-field.cz)*field.ax
                if offset < -45 then left=left+1 elseif offset>45 then right=right+1 end
            end
            if left>=3 and right>=3 then
                split_checked=true
                local ok,handle=pcall(function() return alliance():create_ai_unit_planner() end)
                if ok and handle and handle~=planner then
                    groups[2]={handle=handle,index=2,at=-60000}
                    for _,r in ipairs(field.managed) do
                        if (r.x-field.cx)*field.az>(r.z-field.cz)*field.ax then
                            wings[r.id]=2
                            if planned[r.id] then leave_planner(r.id, r.u) end
                        end
                    end
                end
            end
        end
        local members,added={{},{},{}},{}
        for _,r in ipairs(field.managed) do
            local index=native and primary or wings[r.id] or 1
            local group=groups[index]
            if not planned[r.id] and not nudged[r.id] and can_order(r) then
                remember(r)
                jot('planner','unit',r.id,'key',r.s.key,'group',index)
                save_journal()
                if pcall(function() group.handle:add_units(r.u) end) then
                    planned[r.id],owners[r.id],added[index]=r.u,group.handle,true
                else
                    locked[r.id]=now()+10000
                end
            end
            if planned[r.id] and not r.routing then
                members[index][#members[index]+1]=r
            end
        end
        if native then return end
        local claimed={}
        for index=1,2 do
            if groups[index] then direct_group(groups[index],members[index],field,added[index],claimed) end
        end
    end
    -- In the sieges of November 2026 the planner left units standing all battle and sent
    -- others round the walls for minutes. So in a walled siege it is watched: a unit that
    -- in a whole window neither moved, killed nor shot, or that walked away from the
    -- enemy, is taken out and sent at the nearest enemy. The engine finds the way in.
    -- It goes back to the planner once it is fighting or its time is up.
    local function nearest_enemy(rec, field)
        local best, best_dist = nil, 9999
        for _, e in ipairs(field.standing) do
            local distance = general_dist(rec, e)
            if distance < best_dist then best, best_dist = e, distance end
        end
        return best, best_dist
    end
    local function look(rec, near)
        return {x=rec.x, z=rec.z, at=now(), near=near, kills=rec.u:number_of_enemies_killed(),
            ammo=rec.s.has_ammo and rec.u:ammo_left() or nil}
    end
    local function nudge_plan(rec, e, distance)
        if rec.s.soft then
            -- A caster who cannot fight goes only as far as its spells reach.
            local reach = (rec.s.reach_spell or 130) * .85
            if distance <= reach then return end
            local share = (distance - reach) / distance
            return move(rec.x + (e.x - rec.x) * share, rec.z + (e.z - rec.z) * share, true)
        end
        if rec.s.has_ammo and rec.u:ammo_left()~=0 and (rec.s.shooter or rec.s.arty) then return attack(e, false, true) end
        if rec.s.arty or rec.s.no_melee or (e.flying and not rec.s.fly) then return end
        return melee_order(rec, e, true)
    end
    local function supervise(field)
        field.orders, field.order_limit = 0, T.orders_per_tick
        local time = now()
        for _, rec in ipairs(field.managed) do
            local e, distance = nearest_enemy(rec, field)
            local nudge, ended = nudged[rec.id], false
            local stuck = nudge and time - nudge.start_at >= T.nudge_check and not rec.fighting
                and general_dist(rec, nudge) < T.nudge_progress
            if nudge and (rec.fighting or time >= nudge.until_at or stuck or not can_order(rec)) then
                jot('nudge_end', 'unit', rec.id, 'key', rec.s.key, 'fighting', rec.fighting or nil,
                    'stuck', stuck or nil, 'dist', whole(distance))
                nudged[rec.id], plans[rec.id], nudge, ended = nil, nil, nil, true
                local w = look(rec, distance)
                if stuck then w.at = time + T.watch_window end
                watched[rec.id] = w
            end
            if nudge then
                local plan = e and nudge_plan(rec, e, distance)
                if plan then
                    order(rec, plan, field)
                elseif rec.s.soft then
                    -- Soft caster is already inside spell range; return to planner immediately.
                    nudged[rec.id], plans[rec.id] = nil, nil
                    watched[rec.id] = look(rec, distance)
                end
            elseif not planned[rec.id] or rec.fighting or rec.s.fixed or not can_order(rec) then
                -- A nudge just ended keeps its look, cooldown and all, for when the planner has it again.
                if not ended then watched[rec.id] = nil end
            else
                local seen = watched[rec.id]
                if not seen then
                    watched[rec.id] = look(rec, distance)
                elseif time - seen.at >= T.watch_window then
                    local now_seen = look(rec, distance)
                    local s, idle_hands = rec.s, now_seen.kills == seen.kills
                    -- Horse and monsters cannot climb walls: before anyone fights, waiting
                    -- for a gate is no stall.
                    local can_wait = s.large and not s.fly and field.fights == 0
                    local why = nil
                    if general_dist(rec, seen) < T.stall_move and idle_hands and now_seen.ammo == seen.ammo
                        and not can_wait then
                        why = 'stalled'
                    -- Riders going round and shooters moving to shoot are not walking away.
                    elseif e and idle_hands and not s.flanker and not s.fly and distance > T.stray_far
                        and distance - seen.near > T.stray_gain then
                        why = 'strayed'
                    end
                    watched[rec.id] = now_seen
                    local plan = why and e and nudge_plan(rec, e, distance)
                    if plan then
                        jot('nudge', 'unit', rec.id, 'key', rec.s.key, 'why', why, 'target', e.id,
                            'dist', whole(distance))
                        leave_planner(rec.id, rec.u)
                        nudged[rec.id] = {until_at=time + T.nudge_time, start_at=time, x=rec.x, z=rec.z}
                        plans[rec.id] = nil
                        order(rec, plan, field)
                    end
                end
            end
        end
    end

    local PHASE_TEXT = {hold='固守', advance='推进', battle='接战', pursuit='追击'}
    local function describe(field)
        local paused_units, grouped_units, time = 0, 0, now()
        for _, until_ms in pairs(paused) do
            if until_ms > time then paused_units = paused_units + 1 end
        end
        for _, rec in ipairs(field.managed) do
            if (locked[rec.id] or 0) > time and not controllers[rec.id] then grouped_units = grouped_units + 1 end
        end
        local text = '托管 ' .. #field.managed .. ' 队'
        local pushed = 0
        for _ in pairs(nudged) do pushed = pushed + 1 end
        if planner and (next(planned) or pushed > 0) then
            text = text .. (doctrine ~= 'native' and walled() and ' · 城墙战由原生 AI 指挥' or ' · 原生 AI 指挥')
            if pushed > 0 then text = text .. ' · 督促 ' .. pushed .. ' 队' end
            return text
        end
        text = text .. ' · ' .. (PHASE_TEXT[tactics.phase()] or '待命')
        if paused_units > 0 then text = text .. ' · 玩家接管 ' .. paused_units .. ' 队' end
        if grouped_units > 0 then text = text .. ' · 编组跳过 ' .. grouped_units .. ' 队' end
        return text
    end
    local function run_field(field)
        local seen, live = {}, {}
        for _, rec in ipairs(field.friends) do live[rec.id] = rec.u end
        for _, rec in ipairs(field.managed) do seen[rec.id] = true end
        for id in pairs(adopted) do
            if not seen[id] then release_unit(id, live[id]) end
        end
        if #field.managed == 0 then
            status = mode == 'off' and '未托管' or '托管 0 队'
            return
        end
        -- The planner only fights: chasing the beaten is left to the commander.
        if uses_planner() then
            -- The watch is extra: if it fails, the planner still fights.
            if walled() then
                local ok, err = pcall(supervise, field)
                if not ok and not watch_failed then
                    watch_failed = true
                    log('siege watch failed: ' .. tostring(err))
                end
            end
            sync_native(field)
            status = describe(field)
            return
        end
        for id in pairs(planned) do leave_planner(id, live[id]) end
        nudged, watched = {}, {}
        active_native = nil
        if not field.ax then status = describe(field); return end
        tactics.command(field)
        cast_abilities(field)
        status = describe(field)
    end

    -- The journal ------------------------------------------------------------------
    local function open_journal(field)
        journaling = true
        jot('battle', 'when', os.date('%Y-%m-%d %H:%M:%S'), 'version', data.version, 'type', manager:battle_type(),
            'walled', walled() or nil, 'attacker', attacker, 'mode', mode, 'doctrine', doctrine,
            'friends', #field.friends, 'enemies', #field.enemies, 'free_fire', field.free_fire or nil)
        save_journal()
    end
    local function note_unit(rec)
        local u, plan, mine = rec.u, plans[rec.id], adopted[rec.id] ~= nil
        jot('unit', 'side', rec.friend and 'us' or 'them', 'id', rec.id, 'key', rec.s.key,
            'role', rec.role, 'x', whole(rec.x), 'z', whole(rec.z), 'face', whole(rec.facing),
            'hp', string.format('%.2f', rec.strength), 'men', rec.men, 'kills', u:number_of_enemies_killed(),
            'ammo', rec.s.has_ammo and u:ammo_left() or nil, 'fatigue', u:fatigue_state(),
            'reach', rec.s.has_ammo and whole(rec.s.reach) or nil, 'extended', rec.s.extended or nil,
            'melee', rec.fighting or nil, 'rout', rec.routing or nil, 'waver', rec.wavering or nil,
            'shatter', rec.shattered or nil, 'speed', string.format('%.1f', rec.s.speed),
            'pace', string.format('%.1f', rec.pace), 'shot_at', rec.shot_at or nil,
            'ai', mine or nil, 'idle', mine and u:is_idle() or nil, 'paused', (paused[rec.id] or 0) > now() or nil,
            'order', plan and plan.kind, 'target', plan and plan.target,
            'aim', rec.observed_target, 'flying', rec.flying or nil,
            'job', mine and tactics.doing(rec.id) or nil)
    end
    local function note_field(field)
        jot('field', 'mode', mode, 'doctrine', doctrine, 'phase', tactics.phase(), 'status', status, 'managed', #field.managed,
            'fights', field.fights, 'under_fire', field.under_fire, 'power', whole(field.our_power),
            'enemy_power', whole(field.their_power), 'gap', whole(field.gap),
            'fire_edge',field.fire_edge or nil,'outgunned',field.outgunned or nil,
            'mobile_force',field.mobile_force or nil,'big_threat',field.big_threat or nil,
            'air_threat',field.air_threat or nil,'underdog',field.underdog or nil,'regroup',field.regroup or nil,
            'counterattack',field.counterattack or nil,'severe',field.severe or nil,'short_line',field.short_line or nil,
            'formation',field.formation,'finishing',field.finish or nil,
            'free_fire',field.free_fire or nil,'range_edge',field.range_edge or nil,
            'stop_shoot', field.stop_shoot or nil, 'outflank', field.outflank or nil,
            'counter', field.counter or nil, 'assault', field.assault or nil, 'sectors', field.wings, 'pressure', field.pressure)
        for _, rec in ipairs(field.friends) do note_unit(rec) end
        for _, rec in ipairs(field.enemies) do note_unit(rec) end
    end
    local function picture(field)
        if pictured_at and now() - pictured_at < GENERAL_JOURNAL.every then return end
        pictured_at = now()
        note_field(field)
    end
    local function step()
        local field = read_field()
        if journal and not journaling then pcall(open_journal, field) end
        run_field(field)
        if journaling then pcall(picture, field) end
    end
    function api.tick()
        if finished or not (pursuing or manager:is_conflict_phase()) or manager:is_any_cutscene_running() then return end
        if not begun then api.begin() end
        if mode == 'off' and not next(manual) and not next(adopted) then return end
        local ok, err = pcall(step)
        if ok then
            failures = 0
            save_journal()
            return
        end
        failures = failures + 1
        log('tick failed: ' .. tostring(err))
        if failures >= T.fail_limit then
            mode = 'off'
            manual = {}
            pcall(function()
                local live = {}
                local ok_f, field = pcall(read_field)
                if ok_f and field then
                    for _, r in ipairs(field.friends) do live[r.id] = r.u end
                end
                for id in pairs(adopted) do release_unit(id, live[id]) end
            end)
            status = 'AI 将军已停止：' .. tostring(err)
            jot('note', 'text', status)
            if env.report then env.report(status) end
        end
        save_journal()
    end

    -- From the player ---------------------------------------------------------------
    local function each_player_unit(fn)
        local armies = alliance():armies()
        for a = 1, armies:count() do
            local army = armies:item(a)
            if army:is_player_controlled() then
                local units = army:units()
                for i = 1, units:count() do fn(units:item(i)) end
            end
        end
    end
    local function selected()
        local list = {}
        if not (common and common.get_context_value) then return list end
        each_player_unit(function(u)
            local id = u:unique_ui_id()
            local ok, value = pcall(common.get_context_value, 'CcoBattleUnit', tostring(id), 'IsSelected')
            if ok and value == true then list[#list + 1] = id end
        end)
        return list
    end
    local function game_paused()
        local ok, speed = pcall(common.get_context_value, 'CcoBattleRoot', '', 'TimeControlContext.CurrentSpeed')
        return ok and speed == 0
    end
    function api.player_order()
        if finished then return end
        if issuing then
            jot('echo', 'when', 'inside')
            return
        end
        forget_echoes()
        local time = now()
        -- A click that slips in before an echo uses up its place, and the echo then counts
        -- as the click: either way the unit is held, a moment later at the worst.
        if echoes[1] and not game_paused() then
            jot('echo', 'when', 'later', 'gap', time - table.remove(echoes, 1))
            return
        end
        local list, taken = selected(), 0
        for _, id in ipairs(list) do
            if adopted[id] then
                paused[id] = time + T.player_pause
                plans[id] = nil
                tactics.forget(id)
                taken = taken + 1
            end
        end
        jot('player', 'selected', #list, 'taken', taken)
    end
    -- Whoever stands on the field now is the army; anything later is a reinforcement.
    function api.begin()
        begun = true
        attacker = alliance():is_attacker()
        each_player_unit(function(u)
            if u:is_player_controlled() then
                ours[u:unique_ui_id()] = true
                if u:is_deployed() then starters[u:unique_ui_id()] = true end
            end
        end)
    end
    local MODES = {'off', 'all', 'no_lord', 'reinforcements'}
    function api.cycle_mode()
        for i, name in ipairs(MODES) do
            if name == mode then mode = MODES[i % #MODES + 1]; break end
        end
        manual = {}
        status = mode == 'off' and '未托管' or '已下令，下一秒接手'
        return mode
    end
    function api.set_mode(name) mode = name end
    function api.mode() return mode end
    local DOCTRINES = {'auto', 'attack', 'hold', 'native'}
    function api.cycle_doctrine()
        for i, name in ipairs(DOCTRINES) do
            if name == doctrine then doctrine = DOCTRINES[i % #DOCTRINES + 1]; break end
        end
        tactics.reset()
        return doctrine
    end
    function api.doctrine() return doctrine end
    -- Selected units go to the AI, or come back if any of them is already with it.
    function api.toggle_selected()
        local list = selected()
        if #list == 0 then return nil end
        local take_back = false
        for _, id in ipairs(list) do
            if api.managed(id) then take_back = true end
        end
        for _, id in ipairs(list) do
            manual[id] = not take_back
            paused[id] = nil
        end
        return not take_back, #list
    end
    -- A choice counts from the moment it is made, the units follow on the next tick.
    function api.managed(id)
        if manual[id] ~= nil then return manual[id] end
        return adopted[id] ~= nil
    end
    function api.paused(id) return (paused[id] or 0) > now() end
    function api.owns(u) return ours[u:unique_ui_id()] == true end
    function api.planned(u) return planned[u:unique_ui_id()] ~= nil end
    function api.unplanned(u)
        local id = u:unique_ui_id()
        if planned[id] then
            if planner then pcall(function() owners[id]:remove_units(planned[id]) end) end
            planned[id], owners[id], watched[id] = nil, nil, nil
        end
    end
    function api.victory()
        pursuing = true
        jot('victory')
    end
    function api.stop()
        finished = true
        local live = {}
        local ok_f, field = pcall(read_field)
        if ok_f and field then
            for _, rec in ipairs(field.friends) do live[rec.id] = rec.u end
            if journaling then pcall(note_field, field) end
        end
        if journaling then
            jot('end', 'orders', counts.orders, 'casts', counts.casts)
            save_journal()
            journaling = false
        end
        for id in pairs(adopted) do pcall(release_unit, id, live[id]) end
        for id in pairs(controllers) do drop_controller(id) end
    end
    function api.status() return status end
    function api.counts() return counts end
    function api.phase() return tactics.phase() end

    -- What the tactics may use of the commander: they decide, it deals with the engine.
    tactics = new_general_tactics({
        T=T, plans=plans, now=now, log=log, jot=jot, ground=ground,
        order=order, can_order=can_order, adopt=adopt, hold_fire=hold_fire,
        doctrine=function() return doctrine end,
        attacker=function() return attacker end,
        pursuing=function() return pursuing end,
    })
    return api
end
