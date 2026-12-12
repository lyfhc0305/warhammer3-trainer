-- Simple opposing army AI for offline A/B: advance, shoot in range, attack nearest.
enemy_ai = {started = nil}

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

local function nearest(u, foes)
    local best, best_d = nil, 1e9
    for _, e in ipairs(foes) do
        local d = dist(u, e)
        if d < best_d then best, best_d = e, d end
    end
    return best, best_d
end

local function issue(u, kind, fields)
    fields = fields or {}
    fields.kind, fields.at = kind, clock
    order_log[#order_log + 1] = {unit = u.id, order = fields}
    orders[u.id] = fields
    u.idle = kind == 'halt'
end

function enemy_ai.tick(enemy_units, player_units)
    enemy_units = living(enemy_units)
    player_units = living(player_units)
    if #enemy_units == 0 or #player_units == 0 then return end
    enemy_ai.started = enemy_ai.started or clock
    local elapsed = (clock - enemy_ai.started) / 1000
    for _, u in ipairs(enemy_units) do
        local foe, d = nearest(u, player_units)
        if not foe then break end
        local shooter = (u.reach or 0) > 0 and (u.ammo or 0) > 0
        if u.fighting then
            issue(u, 'attack', {target = foe, run = true, melee_mode = true})
        elseif shooter and d <= (u.reach or 0) * 1.1 then
            u.behaviours = u.behaviours or {}
            u.behaviours.fire_at_will = true
            issue(u, 'halt')
            issue(u, 'attack', {target = foe, run = false, melee_mode = false})
        elseif d <= 50 or (elapsed >= 90 and d <= 120) then
            issue(u, 'attack', {target = foe, run = true, melee_mode = true})
        else
            issue(u, 'move', {x = foe.x, z = foe.z, run = elapsed >= 50 or d <= 220})
        end
    end
end

function enemy_ai.reset()
    enemy_ai.started = nil
end
