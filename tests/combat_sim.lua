-- Combat resolution on top of battlefield_mock: melee + missile ticks, routing, power.
-- Uses the same blow arithmetic as general_tactics (attack/defence/armour/AP).

local function dist(a, b)
    local dx, dz = a.x - b.x, a.z - b.z
    return math.sqrt(dx * dx + dz * dz)
end

local function blows_raw(atk, def)
    local bonus = (def.large and atk.vs_large) or atk.vs_inf or 0
    local hit = math.max(8, math.min(90, 35 + (atk.attack or 30) + bonus - (def.defence or 30))) / 100
    local stopped = math.min(1, (def.armour or 0) / 100) * .75
    local blow = ((atk.damage or 20) + bonus) * (1 - stopped) + (atk.ap_damage or 8)
    local men = atk.single and 1 or math.max(1, atk.men) ^ .75
    local splash = def.large and 1 or (atk.splash or 1)
    local interval = (atk.interval and atk.interval > 0) and atk.interval or 4.5
    return hit * blow * splash / interval * men
end

local function unit_stats(u)
    return {
        men = math.max(0, u.men),
        attack = u.melee_attack or 30,
        defence = u.melee_defence or 30,
        armour = u.armour or 40,
        vs_large = u.vs_large or 0,
        vs_inf = u.vs_inf or 0,
        damage = u.melee_damage or 20,
        ap_damage = u.melee_ap or 8,
        interval = u.melee_interval or 4.5,
        splash = u.splash or 1,
        single = (u.initial or u.men) == 1,
        large = u.large == true,
        hp_each = u.hp_each or (u.initial == 1 and 3000 or 70),
        value = u.value or 500,
    }
end

local function apply_damage(target, dps, seconds)
    if target.men <= 0 or target.routing then return 0 end
    local s = unit_stats(target)
    local pool = s.hp_each * math.max(1, target.men) * math.max(.05, target.hp)
    local lost = dps * seconds
    if lost <= 0 then return 0 end
    local left = math.max(0, pool - lost)
    local frac = left / math.max(1, s.hp_each * math.max(1, target.initial or target.men))
    target.hp = math.max(0, math.min(1, frac))
    if not s.single then
        target.men = math.max(0, math.floor(target.hp * (target.initial or target.men) + .5))
    elseif target.hp <= 0 then
        target.men = 0
    end
    if target.hp <= .15 or target.men <= 0 then
        target.routing = true
        target.fighting = false
        target.idle = true
    elseif target.hp <= .35 then
        target.wavering = true
    end
    return lost
end

local function living(army_lists)
    local out = {}
    for _, list in ipairs(army_lists) do
        for _, army in ipairs(list) do
            for _, u in ipairs(army.items) do
                if u.men > 0 and not u.routing and u.hp > 0 then out[#out + 1] = u end
            end
        end
    end
    return out
end

local function power_of(units)
    local total = 0
    for _, u in ipairs(units) do
        total = total + (u.value or 500) * (.35 + .65 * math.max(0, u.hp))
    end
    return total
end

local function mean_hp(units)
    if #units == 0 then return 0 end
    local s = 0
    for _, u in ipairs(units) do s = s + math.max(0, u.hp) end
    return s / #units
end

-- Resolve one combat tick after orders have been issued / units marched.
function resolve_combat(seconds)
    seconds = seconds or 1
    local players = living({player_armies})
    local enemies = living({enemy_armies})
    -- Clear stale fighting flags when partners are gone / far.
    for _, group in ipairs({players, enemies}) do
        for _, u in ipairs(group) do
            if u.fighting then
                local still = false
                local foes = u.side == 'player' and enemies or players
                for _, e in ipairs(foes) do
                    if e.fighting and dist(u, e) <= 8 then still = true; break end
                end
                if not still then u.fighting = false end
            end
        end
    end
    -- Melee: mutual blows while in contact.
    for _, u in ipairs(players) do
        if u.fighting then
            for _, e in ipairs(enemies) do
                if e.fighting and dist(u, e) <= 8 then
                    apply_damage(e, blows_raw(unit_stats(u), unit_stats(e)), seconds)
                    apply_damage(u, blows_raw(unit_stats(e), unit_stats(u)), seconds)
                end
            end
        end
    end
    -- Missile: fire-at-will or an attack order with ranged mode, while not in melee.
    local function shooters_of(units)
        local out = {}
        for _, u in ipairs(units) do
            if u.reach and u.reach > 0 and (u.ammo or 0) > 0 and not u.fighting and not u.routing then
                local faw = u.behaviours and u.behaviours.fire_at_will
                local o = orders[u.id]
                local ranged_attack = o and o.kind == 'attack' and o.melee_mode ~= true
                if faw ~= false and (faw or ranged_attack) then out[#out + 1] = u end
            end
        end
        return out
    end
    local function volley(shooter, foes)
        local best, best_d = nil, 1e9
        local o = orders[shooter.id]
        if o and o.kind == 'attack' and o.target and o.target.men > 0 and not o.target.routing then
            if dist(shooter, o.target) <= shooter.reach then best = o.target end
        end
        if not best then
            for _, e in ipairs(foes) do
                local d = dist(shooter, e)
                if d <= shooter.reach and d < best_d then best, best_d = e, d end
            end
        end
        if not best then return end
        -- Rough missile DPS: scale melee blow by a missile factor; spend ammo.
        local atk = unit_stats(shooter)
        atk.damage = (shooter.missile_damage or atk.damage)
        atk.ap_damage = (shooter.missile_ap or atk.ap_damage)
        atk.interval = shooter.missile_interval or 4
        local dps = blows_raw(atk, unit_stats(best)) * .55
        apply_damage(best, dps, seconds)
        local spent = math.max(1, math.floor(seconds * 2))
        shooter.ammo = math.max(0, (shooter.ammo or 0) - spent)
        best.shot_at = true
        shooter.shot_at = shooter.shot_at  -- no-op keep
        shooter.kills = (shooter.kills or 0)
    end
    for _, u in ipairs(shooters_of(players)) do volley(u, enemies) end
    for _, u in ipairs(shooters_of(enemies)) do volley(u, players) end
end

function army_score(side)
    local units = living(side == 'player' and {player_armies} or {enemy_armies})
    local all = {}
    local lists = side == 'player' and player_armies or enemy_armies
    for _, army in ipairs(lists) do
        for _, u in ipairs(army.items) do all[#all + 1] = u end
    end
    return {
        alive = #units,
        total = #all,
        power = math.floor(power_of(units) + .5),
        mean_hp = mean_hp(all),
        wiped = #units == 0,
    }
end

function battle_over()
    return army_score('player').wiped or army_score('enemy').wiped
end
