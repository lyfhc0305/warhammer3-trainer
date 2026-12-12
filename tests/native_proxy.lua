-- Behavioral reconstruction of WH3 native battle AI from fair A/B log
-- 2026-12-11 20:52 (doctrine=native, HEF vs CST).
--
-- Not a decompilation: the engine AI is closed-source. These rules are what the
-- journal shows native actually did, expressed as orders the mock can execute.
--
-- Observed timeline (player HEF, enemy roughly +z):
--   0–55s   whole army advances continuously (~3–4 m/s; cav/dragon speed up later)
--   55–70s  skycutter + court guards halt and spend ammo (still ~100–120m short of line)
--   80–85s  silver helms in melee (before infantry)
--   90s     star dragon in melee
--   95–100s white lions / silverpelts in melee
--   110s    lord joins
--   no raid micro; cavalry fights, it does not re-task every tick

native_proxy = {started = nil}

local function dist(a, b)
    local dx, dz = a.x - b.x, a.z - b.z
    return math.sqrt(dx * dx + dz * dz)
end

local function living(items)
    local out = {}
    for _, u in ipairs(items) do
        if u.men > 0 and not u.routing and (u.hp or 1) > 0 then out[#out + 1] = u end
    end
    return out
end

local function centroid(units)
    local x, z, n = 0, 0, 0
    for _, u in ipairs(units) do x, z, n = x + u.x, z + u.z, n + 1 end
    if n == 0 then return 0, 0 end
    return x / n, z / n
end

local function nearest(u, foes)
    local best, best_d = nil, 1e9
    for _, e in ipairs(foes) do
        local d = dist(u, e)
        if d < best_d then best, best_d = e, d end
    end
    return best, best_d
end

local function is_shooter(u)
    return (u.reach or 0) > 0 and (u.start_ammo or u.ammo or 0) > 0
end

local function is_cavalry(u)
    local c = u.class or ''
    return c == 'cav_shk' or c == 'cav_mel' or c == 'cav_mis' or c == 'chariot' or u.cavalry == true
end

local function is_monster(u)
    return (u.initial or u.men) == 1 and (u.large or u.flies or (u.hp_each or 0) >= 2000)
end

local function issue(u, kind, fields)
    fields = fields or {}
    fields.kind, fields.at = kind, clock
    order_log[#order_log + 1] = {unit = u.id, order = fields}
    orders[u.id] = fields
    u.idle = kind == 'halt'
    u.script_held = true
end

local function attack(u, target, run, melee)
    u.behaviours = u.behaviours or {}
    if is_shooter(u) and not melee then
        u.behaviours.fire_at_will = true
    end
    issue(u, 'attack', {target = target, run = run, melee_mode = melee and true or false})
end

local function move_to(u, x, z, run)
    issue(u, 'move', {x = x, z = z, run = run})
end

local function halt(u)
    u.behaviours = u.behaviours or {}
    if is_shooter(u) then u.behaviours.fire_at_will = true end
    issue(u, 'halt')
end

function native_proxy.tick(player_units, enemy_units)
    player_units = living(player_units)
    enemy_units = living(enemy_units)
    if #player_units == 0 or #enemy_units == 0 then return end
    native_proxy.started = native_proxy.started or clock
    local elapsed = (clock - native_proxy.started) / 1000
    local ex, ez = centroid(enemy_units)
    local px, pz = centroid(player_units)
    local gap = math.sqrt((ex - px) ^ 2 + (ez - pz) ^ 2)

    -- Infantry "front" along approach for aligning monsters/lords with the line.
    local front_z = -1e9
    for _, u in ipairs(player_units) do
        if not is_shooter(u) and not is_cavalry(u) and not is_monster(u) then
            front_z = math.max(front_z, u.z)
        end
    end
    if front_z < -1e8 then front_z = pz end

    for _, u in ipairs(player_units) do
        if u.fighting then
            -- Stay in the fight; native does not pull out for raid re-tasks.
            local foe = nearest(u, enemy_units)
            if foe then attack(u, foe, true, true) end
        elseif is_shooter(u) and (u.ammo or 0) > 0 then
            local foe, d = nearest(u, enemy_units)
            -- Log: bows opened at ~55–70s while still short of the melee line.
            local open = foe and (d <= (u.reach or 0) * 1.05 or (elapsed >= 55 and d <= (u.reach or 0) * 1.35))
            if open then
                halt(u)
                attack(u, foe, false, false)
            else
                move_to(u, u.x + (ex - u.x) * .35, u.z + (ez - u.z) * .35, gap <= 280 or elapsed >= 40)
            end
        elseif is_cavalry(u) then
            local foe = nearest(u, enemy_units)
            -- Log: helms hit ~80s, before infantry; they run once the gap is inside ~220.
            if foe and (gap <= 220 or elapsed >= 55 or dist(u, foe) <= 140) then
                attack(u, foe, true, true)
            else
                move_to(u, ex, ez, elapsed >= 35 or gap <= 280)
            end
        elseif is_monster(u) or u.lord then
            local foe = nearest(u, enemy_units)
            -- Log: dragon ~90s, lord ~110s — with / just after the infantry contact.
            local line_close = front_z > -1e8 and (ez - front_z) <= 140
            if foe and (line_close or gap <= 130 or elapsed >= 85) then
                attack(u, foe, true, true)
            else
                local aim_z = math.min(u.z + 80, front_z + 10)
                move_to(u, u.x * .3 + px * .7, aim_z, gap <= 250 or elapsed >= 45)
            end
        else
            -- Line infantry: continuous advance, speed up into contact.
            local foe, d = nearest(u, enemy_units)
            if foe and (d <= 45 or (gap <= 120 and elapsed >= 70)) then
                attack(u, foe, true, true)
            else
                move_to(u, ex, ez, gap <= 200 or elapsed >= 70)
            end
        end
    end
end

function native_proxy.reset()
    native_proxy.started = nil
end
