-- Field commander 2.29. Each sector competes for a local tactic. Ranged
-- solutions are computed first; only a useful volley may delay a friendly line.
-- Melee slots are allocated by scarcity and marginal value, then orders are
-- issued by urgency. Unit manoeuvres survive replans until interrupted.
local FAR = 1e9
local TACTICS_TUNE = {
    hold_limit=150000, march_seconds=18, march_interval=5500, march_run_interval=3200,
    superior_gap=155, superior_ratio=1.5,
    march_run_gap=220, march_fire_gap=380, contact=110, commit_gap=175, short_step=8,
    stall_limit=14000, detour_limit=14000, rescue_range=130, evade_turn=8000, evade_limit=16000,
    screen_setup=7000, screen_duration=25000, screen_rearm=20000,
    lag_limit=150, pursuit_delay=1500, reserve_size=12, reserve_time=45000,
    sector_width=150, volley_silence=10000, volley_max=28000, advance_lock=16000,
    stick=1.6, mission_hold=14000, engage=45, front_band=45, chase_reach=40,
    leader_edge=.7, caster_edge=1.6, focus_cap=3, raid_speed=7, raid_share=.5, raid_min_hp=.5,
    wing_margin=60, wary_shots=1000, wary_gap=160, launch_lead=2, launch_window=6,
    charge_wait=8000, lane=45, hunt_reach=100, charge=70, melee_run_range=160,
    flank_reach=45, charge_hold=6000, charge_gap=14000, breakoff=55, ride_out=8000,
    brace_range=80, brace_hold=12000, charging=5, safe_gap=22, clear_line=14,
    flank_shot=70, shooter_hold=9000, fast_target=8.5, silent_limit=20000, silent_skip=30000,
    following=1.5, caster_room=50, caster_setback=30, rest_hp=.3, recover_hp=.45,
    rotate_relief=80, rotate_back=60, rotate_min=.25, rotate_gap=30000,
    melee_hold=8000, pursue_time=10500, pursue_distance=65, escort_radius=105,
}
-- Combat arithmetic ----------------------------------------------------------------
-- 1 from behind, 0 head on, seen from the target's own facing.
local function rear_of(attacker, target)
    local dx, dz = attacker.x - target.x, attacker.z - target.z
    local length = math.sqrt(dx * dx + dz * dz)
    if length < 1 then return .5 end
    local angle = math.rad(target.facing)
    local front = (dx * math.sin(angle) + dz * math.cos(angle)) / length
    return (1 - front) / 2
end

-- Damage per second from the game's own numbers: the chance to hit, what gets through the
-- armour, how often, and how many men of a block can reach the enemy at once.
local function blows(a, e)
    local s, t = a.s, e.s
    local bonus = t.large and s.vs_large or s.vs_inf
    local hit = math.max(8, math.min(90, 35 + s.attack + bonus - t.defence)) / 100
    local stopped = math.min(1, t.armour / 100) * .75
    local blow = (s.damage + bonus) * (1 - stopped) + s.ap_damage
    local men = s.single and 1 or math.max(1, a.men) ^ .75
    return hit * blow * (t.large and 1 or s.splash) / s.interval * men
end

-- Relative sustained pressure. A crew serves its engines. An archer
-- regiment contributes individual shots. Unknown profiles fall back
-- to a fraction of the card's fighting value.
local function fire_pressure(r)
    local s=r.s
    if not (s.shooter or s.arty) or r.u:ammo_left()==0 then return 0 end
    if not s.ranged_rate or s.ranged_rate<=0 then return r.worth*.15 end
    local count=r.men
    if s.engines and s.engines>0 then count=math.min(count,s.engines) end
    return s.ranged_rate*math.max(1,count)
end

-- Extended range changes the first possible shot. A boosted skirmisher
-- still belongs in the mobile wing, not in a siege battery.
local function role_range(s)
    return s.extended and s.nominal or s.reach
end

local function toughness(rec)
    return rec.s.hp * rec.s.initial * math.max(.05, rec.strength)
end

-- Above 1 this unit wins the exchange, below 1 it loses it.
local function combat_edge(a, e)
    local needed = toughness(e) / math.max(1, blows(a, e))
    local left = toughness(a) / math.max(1, blows(e, a))
    return math.max(.33, math.min(3, left / needed))
end

local function can_melee(a, e)
    local s = a.s
    if s.no_melee then return false end
    if e.flying then return s.fly end
    return not s.always_fly
end

-- Whatever stays where it is and hurts from there, rather than coming for anybody.
local function stands_off(e)
    return e.s.shooter or e.s.arty or e.s.soft
end

-- Could a ride from a to e run into something that fights? Flyers go over it all.
local function lane_open(a, e, enemies, margin)
    if a.s.fly then return true end
    local dx, dz = e.x - a.x, e.z - a.z
    local length = math.max(1, math.sqrt(dx * dx + dz * dz))
    for _, other in ipairs(enemies) do
        if other ~= e and not other.flying and not stands_off(other) then
            local fx, fz = other.x - a.x, other.z - a.z
            local along = (fx * dx + fz * dz) / length
            local aside = math.abs(fx * dz - fz * dx) / length
            if along > 0 and along < length and aside < (margin or TACTICS_TUNE.lane) then return false end
        end
    end
    return true
end

-- Is there a friend on the line of fire?
local function line_blocked(a, e, friends)
    local dx, dz = e.x - a.x, e.z - a.z
    local length = math.max(1, math.sqrt(dx * dx + dz * dz))
    for _, f in ipairs(friends) do
        if f ~= a and (not a.id or f.id~=a.id) and not f.flying then
            local fx, fz = f.x - a.x, f.z - a.z
            local along = (fx * dx + fz * dz) / length
            local aside = math.abs(fx * dz - fz * dx) / length
            if along > 0 and along < length and aside < TACTICS_TUNE.clear_line then
                -- Right by the target only the angle matters: from 60 degrees off the
                -- shot passes along the fight instead of through it.
                local short = length - along
                if short > 12 or short / math.max(1, math.sqrt(short * short + aside * aside)) > .5 then return true end
            end
        end
    end
    return false
end

-- Flat shots hit whoever stands in the way, so they need an open line. Arcing shots from
-- behind or beside our own men come down on the enemy. Shells are never dropped next to
-- friends, and large single targets are hit rather than the men around them.
local function safe_shot(a, e, friends)
    if a.s.direct and not a.flying and not a.s.arty and line_blocked(a, e, friends) then return false end
    if e.near >= TACTICS_TUNE.safe_gap or (e.s.single and e.s.large) then return true end
    return not a.s.arty
end

-- What a shot at e is worth, before counting who else is shooting at it.
local function shot_worth(a, e, field)
    local s, t = a.s, e.s
    local score = math.sqrt(e.worth)
    -- Shields only count from the front, and not against shells.
    if not s.arty then score = score * (1 - t.block / 100 * (1 - rear_of(a, e))) end
    local protection=math.min(t.armour,150)/(s.arty and 500 or 260)
    if s.ranged_ap then
        protection=protection*(1-s.ranged_ap/100)
        local bonus=t.large and s.ranged_large or s.ranged_inf
        score=score*(1+math.min(.8,(bonus or 0)/30))
        if s.ranged_ap>=60 and t.armour>=80 then score=score*1.3 end
    end
    score=score*(1-protection)
    if e.flying and field.air_threat then score=score*1.65 end
    -- Suppress ranged formations before their second volley.
    if t.shooter or t.arty then score = score * 2.25 end
    if t.mage and t.single then score = score * 1.5 end
    if e.routing then score = score * .2 end
    if e.wavering then score = score * 1.85 end
    if e.s.lord or (e.s.single and e.s.high) then score = score * 1.65 end
    if e.strength <= .35 then score = score * 1.85 end
    if s.arty and s.direct then
        -- A cannon ball goes through one thing: the bigger the better.
        if t.large then score = score * (t.single and 1.8 or 1.4)
        else score = score * (.5 + .5 * math.min(e.men, 100) / 100) end
    elseif s.arty then
        -- Shells are wasted on anything small or fast.
        if t.single then score = score * .5 end
        if t.large and not t.arty then score = score * .8 end
        score = score * (.6 + .4 * math.min(e.men, 100) / 100)
    end
    -- A free target beats one tied up with friends, whatever the angle.
    if e.near < TACTICS_TUNE.safe_gap and (field.formation or not field.free_fire) then score = score * .6 end
    -- Whoever is shooting at us is the first to be shot.
    if e.aiming then score = score * 1.35 end
    return score * (1.5 - e.strength * .5)
end

-- Fire breaks a unit when it comes together: a few shooters on one target, not one on
-- each. Past that it is wasted on what is already going down.
local function focused(score, e, others)
    local cap = (e.s.single or e.men < 30) and 1 or TACTICS_TUNE.focus_cap - 1
    if others <= cap then return score * (1 + .35 * others) end
    return score * (1 + .35 * cap) / (1 + .8 * (others - cap))
end

new_general_tactics = function(ctx)
    local T, C = ctx.T, TACTICS_TUNE
    local now, plans = ctx.now, ctx.plans
    local tactics = {}
    local KEEP = {}
    local phase, phase_at, hold_gap = nil, 0, 9999
    local march_at, march_slot, last_run, empty_since = -60000, {}, false, nil
    local assigned, jobs, reserves = {}, {}, nil
    local fight_since, broke_at, braced, resting, rotated_at = {}, {}, {}, {}, {}
    local shots, ignored, evasion, progress, exposed = {}, {}, {}, {}, {}
    local raid_retry, pursued = {}, {}
    local S = {}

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
    local function ground(x, z) return ctx.ground(x, z) end
    local function exhausted(rec) return rec.u:fatigue_state() == 'threshold_exhausted' end

    -- Picture ----------------------------------------------------------------------
    local function role_of(s)
        if s.arty then return 'arty' end
        if s.shooter then return 'shooter' end
        if s.mage then return 'caster' end
        -- Lone large entities (dragons, heroes on mounts, brood horrors, black coaches…) are
        -- often CA-tagged flanker; they still fight as single monsters, not as a cavalry pack.
        if s.single and (s.high or s.large) then return 'hero' end
        if s.flanker then return 'cavalry' end
        return 'line'
    end
    local function along(field, rec)
        return (rec.x - field.cx) * field.ax + (rec.z - field.cz) * field.az
    end
    local function lateral(field, rec)
        return (rec.x - field.cx) * field.az - (rec.z - field.cz) * field.ax
    end
    local function picture(field)
        local front, riders, enemy_front, any_front = -9999, -9999, 9999, 9999
        for _, rec in ipairs(field.friends) do
            rec.role = role_of(rec.s)
            rec.along = along(field, rec)
            if not rec.routing then
                local s = rec.s
                if not (s.shooter or s.arty or s.mage) then
                    -- The line is the men on foot: a charge far ahead of them is no line to stand behind.
                    if s.flanker or s.single then riders = math.max(riders, rec.along)
                    else front = math.max(front, rec.along) end
                end
                for _, e in ipairs(field.enemies) do
                    if rec.flying == e.flying or rec.fighting then
                        local distance = general_dist(rec, e)
                        if distance < e.near then e.near = distance end
                        if distance < 12 and e.fighting and (s.shooter or s.arty or s.mage or s.lord) then
                            e.threatens_support = true
                        end
                        -- Who holds whom, and who is getting the worse of it.
                        if distance < 15 and e.fighting and rec.fighting then
                            e.held = (e.held or 0) + 1
                            if rec.wavering or rec.strength < .4 then e.beating = true end
                        end
                    end
                end
            end
        end
        -- Skirmishers, horsemen and lone heroes out in front are not the enemy line.
        for _, e in ipairs(field.standing) do
            e.along = along(field, e)
            any_front = math.min(any_front, e.along)
            local t = e.s
            if not (t.harasser or t.shooter or t.arty or t.single or t.flanker) then
                enemy_front = math.min(enemy_front, e.along)
            end
        end
        if #field.standing == 0 and field.ex then
            enemy_front = along(field, {x=field.ex, z=field.ez})
        elseif enemy_front == 9999 then
            enemy_front = any_front
        end
        for _, rec in ipairs(field.managed) do
            rec.nearest, rec.nearest_dist, rec.threat, rec.threat_dist = nil, 9999, nil, 9999
            for _, e in ipairs(field.standing) do
                local distance = general_dist(rec, e)
                if distance < rec.nearest_dist then rec.nearest, rec.nearest_dist = e, distance end
                -- Nothing busy with our line, or standing off to shoot, is coming for this unit.
                if distance < rec.threat_dist and not e.fighting and not e.s.shooter and not e.s.arty then
                    rec.threat, rec.threat_dist = e, distance
                end
            end
        end
        for _,rec in ipairs(field.managed) do
            if rec.nearest and rec.nearest_dist>rec.s.reach and rec.s.has_ammo
                and (rec.s.shooter or rec.s.arty) and rec.u:ammo_left()~=0 then
                rec.long_shot=rec.u:unit_in_range(rec.nearest.u)
            end
        end
        if front == -9999 then front = riders end
        local anchor = 9999
        for _, rec in ipairs(field.friends) do
            if not rec.routing and rec.role == 'line' and front - rec.along <= C.lag_limit then
                anchor = math.min(anchor, rec.along)
            end
        end
        field.line_anchor = anchor < 9999 and anchor or front
        field.front, field.enemy_front = front, enemy_front
        field.gap = enemy_front - (front > -9999 and front or 0)
    end
    -- Who is working round our flanks, who makes for the men who cannot fight back, and
    -- whose bows are on us.
    local function note_threats(field)
        local function mark(u)
            local e = u and field.by_id[u:unique_ui_id()]
            if e and not stands_off(e) then e.flanking = true end
        end
        local ids = {}
        for _, rec in ipairs(field.friends) do
            ids[rec.id] = rec
            if not rec.routing then
                local u = rec.u
                if u:is_left_flank_threatened() then mark(u:left_flank_threat()) end
                if u:is_right_flank_threatened() then mark(u:right_flank_threat()) end
                if u:is_rear_flank_threatened() then mark(u:rear_threat()) end
            end
        end
        for _, e in ipairs(field.standing) do
            if stands_off(e) then
                local target = (e.s.shooter or e.s.arty) and e.u:current_target()
                if target and ids[target:unique_ui_id()] then
                    e.aiming,e.observed_target=true,target:unique_ui_id()
                end
            else
                local target = e.near < 150 and e.u:current_target()
                local rec = target and ids[target:unique_ui_id()]
                e.observed_target=rec and rec.id or nil
                if rec and not rec.routing and (rec.s.shooter or rec.s.arty)
                    and (e.s.flanker or e.s.fly or e.s.speed>=7) and general_dist(rec,e)<=C.escort_radius then
                    field.rear_alarm=true
                end
                -- An attack order on a distant archer is an intention.
                -- Pull the screen apart only within support range.
                if rec and not rec.routing and (rec.s.mage or rec.s.lord or #field.managed<4
                    or general_dist(e,rec)<C.rescue_range)
                    and (rec.s.shooter or rec.s.arty or rec.s.mage or rec.s.lord) then
                    e.threatens_support=true
                end
            end
        end
    end

    -- Compare the active force on each tick. Reinforcements, depleted
    -- ammunition and a collapsed wing can change the plan mid-battle.
    local function capabilities(units)
        local a={fire=0,reach=0,nominal=0,foot=0,fast=0,large=0,air=0,melee=0,shooters=0,artillery=0}
        for _,r in ipairs(units) do
            if not r.routing then
                local s=r.s
                if r.flying then a.air=a.air+1 end
                if s.large then a.large=a.large+r.power end
                if (s.shooter or s.arty) and s.has_ammo and r.u:ammo_left()~=0 then
                    a.shooters=a.shooters+1
                    if not r.fighting then
                        -- Mounted officers have range, but cannot supply a regiment's volley.
                        local platform=s.single and not s.arty and .32 or 1
                        local weight=r.power*math.min(2,s.reach/150)*platform
                        a.fire=a.fire+weight
                        a.reach=math.max(a.reach,s.reach)
                        a.nominal=math.max(a.nominal,role_range(s))
                        if s.arty then a.artillery=a.artillery+1 end
                    end
                elseif not s.arty and not s.soft and not s.no_melee then
                    a.melee=a.melee+1
                    if not s.flanker and not s.single then a.foot=a.foot+1 end
                    if s.flanker or s.fly or s.speed>=7 then a.fast=a.fast+1 end
                end
            end
        end
        return a
    end
    local function compare_forces(f)
        local a,b=capabilities(f.managed),capabilities(f.standing)
        f.ours,f.foes=a,b
        f.underdog=f.their_power>0 and (f.our_power<.91*f.their_power
            or (#f.friends*5<=#f.standing*4 and f.our_power<=f.their_power))
        -- A foot line without a mobile wing cannot afford a long lateral pivot.
        f.wall=a.fast<=1 and a.foot>=2 and a.foot*2>=a.melee
        f.air_threat=b.air>0 and a.shooters>0
        if #f.managed<4 or #f.standing<2 then return end
        f.outgunned=b.fire>1.25*a.fire+300 and b.reach>=a.reach-15
        f.fire_edge=a.fire>1.25*b.fire+300 and a.reach>=b.reach and a.shooters>=2
        f.big_threat=b.large>f.their_power*.45
        f.mobile_force=a.fast>=3 and a.fast>a.foot
    end

    -- Stance -----------------------------------------------------------------------
    local sector_state, previous_ammo = {}, {}
    local direction, pressure, pressure_at
    local function set_phase(name)
        if name==phase then return end
        if phase=='advance' then march_slot={} end
        phase,phase_at,hold_gap=name,now(),FAR
        ctx.log('phase: '..name)
    end

    -- Strategic intent only. A wing can still manoeuvre while another wing fights.
    local function intent(f)
        local t,doctrine=now(),ctx.doctrine()
        if ctx.pursuing() then return set_phase('pursuit') end
        if doctrine=='hold' then return set_phase('hold') end
        if #f.standing==0 and #f.enemies>0 then
            empty_since=empty_since or t
            if not phase or t-empty_since>=C.pursuit_delay then set_phase('pursuit') end
            return
        end
        if phase=='pursuit' then set_phase('battle') end
        empty_since=nil
        if not phase then
            local attack=doctrine=='attack' or ctx.attacker() or (#f.standing>0 and
                (f.our_power>2.5*f.their_power or (f.our_power>1.3*f.their_power and f.our_shots<=1.2*f.their_shots)))
            set_phase(attack and 'advance' or 'hold')
        end
        if phase=='battle' and #f.standing==0 and f.fights==0 then set_phase('advance') end
        if f.fights>0 or f.gap<C.contact+C.short_step then set_phase('battle') end
        if phase=='hold' then
            local active=false
            for _,r in ipairs(f.managed) do
                local old=plans[r.id]
                if old and old.ranged and not r.u:is_idle() then active=true end
            end
            if active or f.gap<hold_gap-10 then hold_gap,phase_at=math.min(hold_gap,f.gap),t end
            if (f.under_fire>=2 and f.our_shots<=f.their_shots) or t-phase_at>=C.hold_limit
                or (#f.standing>0 and f.our_power>2.5*f.their_power and t-phase_at>=30000) then
                set_phase('advance')
            end
        end
        if phase=='advance' and f.gap<=(f.outgunned and f.foes.artillery==0 and 210 or C.commit_gap)+(f.under_fire>0 and 5 or 0) then set_phase('battle') end
        f.march_run=#f.standing>0 and (f.gap<=C.march_run_gap or (f.under_fire>0 and f.gap<=C.march_fire_gap))
        if f.outgunned and f.gap<math.min(360,f.foes.reach+80) then f.march_run=true end
        if f.fire_edge and f.gap<260 and f.fights==0 and f.under_fire==0 then f.march_run=false end
        if phase=='advance' or phase=='battle' then
            if t-march_at>=(f.march_run and C.march_run_interval or C.march_interval) or (f.march_run and not last_run) then
                f.march,march_at=true,t
            end
            last_run=f.march_run
        end
    end
    -- Far behind the front a unit runs: the fight will not wait for it.
    local function lagging(rec, field)
        return field.front > -9999 and field.front - rec.along > C.lag_limit
    end
    -- On foot there is no catching what is faster, unless it stands and fights.
    local function catchable(rec, e)
        if not can_melee(rec, e) then return false end
        return e.fighting or e.s.speed <= rec.s.speed * 1.2 or general_dist(rec, e) <= C.chase_reach
    end
    -- The line fights the line. What stands behind it is for the cavalry, unless it is
    -- already in reach of something that must be protected.
    local function line_target(rec, e, field)
        if not catchable(rec, e) then return false end
        if e.fighting or e.threatens_support or e.flanking then return true end
        if (e.s.shooter or e.s.arty) and general_dist(rec, e) > C.chase_reach then return false end
        return e.along <= field.enemy_front + C.front_band
    end
    -- Seconds until the nearest of our men on foot reaches this enemy.
    local function line_eta(e, field)
        if e.line_eta then return e.line_eta end
        local best = FAR
        for _, f in ipairs(field.friends) do
            if not f.routing and f.role == 'line' and f.s.speed > 0 then
                best = math.min(best, general_dist(f, e) / f.s.speed)
            end
        end
        e.line_eta = best
        return best
    end
    -- A charge at their line leaves so that it lands as our men do: not before them, and not
    -- so long after that it is a ride across the field. Never at spears with nothing else to do.
    local function timed(a, e, field)
        if stands_off(e) or e.along > field.enemy_front + C.front_band then return false end
        if a.s.large and e.s.spear and not e.fighting then return false end
        local ride, march = general_dist(a, e) / math.max(1, a.s.speed), line_eta(e, field)
        return ride >= march - C.launch_lead and ride <= march + C.launch_window
    end
    local function intercept(e)
        return e.threatens_support or e.flanking or e.beating
    end
    local function hunt_value(rec, e, field)
        local s = rec.s
        if rec.role ~= 'cavalry' or s.high or not e.routing or e.shattered or phase == 'hold'
            or pursued[e.id] then return end
        local distance = general_dist(rec, e)
        if distance > C.hunt_reach or s.speed < e.s.speed * 1.05 or not can_melee(rec, e) then return end
        if not lane_open(rec, e, field.standing) then return end
        return (100 + e.worth) / (1 + distance / 60)
    end
    -- Reflexes -----------------------------------------------------------------------
    -- Leaders are worth more alive than in one more exchange of blows.
    local function needs_rest(rec)
        local s = rec.s
        if not (s.lord or (s.high and s.single)) or phase == 'pursuit' then return false end
        if resting[rec.id] then
            if rec.strength >= C.recover_hp then resting[rec.id] = nil; return false end
            return true
        end
        if rec.strength <= C.rest_hp and rec.nearest_dist < 40 then
            resting[rec.id] = true
            return true
        end
        return false
    end
    local function plan_rest(rec, field)
        local x, z = field.cx - field.ax * 60, field.cz - field.az * 60
        if math.abs(x - rec.x) + math.abs(z - rec.z) < 30 then return KEEP end
        local plan = move(x, z, true)
        plan.urgent = true
        return plan
    end
    -- Spears stand and take a charge: running out to meet it throws the bonus away. A charge
    -- that does not arrive is given up on, or the spears would stand there all day.
    local function plan_brace(rec, field)
        if not (rec.s.spear and rec.s.brace) then return end
        for _, e in ipairs(field.standing) do
            if e.s.large and e.pace >= C.charging and not e.fighting and not e.flying
                and general_dist(rec, e) <= C.brace_range and rear_of(rec, e) < .2 then
                braced[rec.id] = braced[rec.id] or now()
                if now() - braced[rec.id] > C.brace_hold then return end
                local width = rec.u:ordered_width()
                local plan = move(rec.x, rec.z, false, general_bearing(e.x - rec.x, e.z - rec.z),
                    width and width > 0 and width or nil)
                plan.urgent = true
                return plan
            end
        end
        braced[rec.id] = nil
    end
    -- An attack order keeps shooting whatever fire at will says, so it has to be called off.
    local function cease_fire(rec)
        local old = plans[rec.id]
        if old and old.kind == 'attack' and old.ranged then return {kind='halt', urgent=true} end
    end
    -- Even a melee does not end that walk: the order drags them along when the enemy rides on.
    local function stop_following(rec)
        if rec.s.shooter and not rec.s.flanker and rec.pace >= C.following then return cease_fire(rec) end
    end
    -- Backs away from what is about to reach it, unless that is faster anyway or our line covers it.
    local function back_away(rec, field)
        local e = rec.threat
        if not e or rec.fighting or (rec.flying and not e.flying) or rec.threat_dist >= 35
            or e.s.speed > rec.s.speed * 1.25 then return end
        for _, f in ipairs(field.friends) do
            if f ~= rec and not (f.routing or f.s.shooter or f.s.arty or f.s.mage) and general_dist(f, e) < 18 then
                return
            end
        end
        -- A foot unit running at the speed of its pursuer can drag both
        -- armies across the map. Only kite indefinitely when we gain ground.
        local turn
        if rec.role=='shooter' then
            local t=now()
            local escape=evasion[rec.id]
            if not escape or t-escape.last>4000 then
                escape={since=t}
                evasion[rec.id]=escape
            end
            escape.last=t
            local duration=t-escape.since
            if rec.s.speed<=e.s.speed*1.08 then
                if duration>=C.evade_limit then return end
                turn=duration>=C.evade_turn
            elseif duration>=2*C.evade_limit then
                -- Trading speed for distance failed even with a speed edge.
                return
            end
        end
        local spread = math.max(1, rec.threat_dist)
        local ux, uz = (rec.x - e.x) / spread, (rec.z - e.z) / spread
        if turn and not rec.flying then
            local guard,nearest=nil,100
            for _,f in ipairs(field.friends) do
                if f~=rec and f.role=='line' and not f.routing and not f.flying then
                    local d=general_dist(rec,f)
                    if d<nearest then guard,nearest=f,d end
                end
            end
            if guard then
                local side=((guard.x-rec.x)*uz-(guard.z-rec.z)*ux>=0) and 1 or -1
                local x,z=rec.x+ux*20+uz*side*52,rec.z+uz*20-ux*side*52
                if rec.u:can_reach_position(ground(x,z)) then
                    local step=move(x,z,true)
                    step.urgent=true
                    return step
                end
            end
        end
        local plan = move(rec.x + ux * 50 - field.ax * 20, rec.z + uz * 50 - field.az * 20, true)
        plan.urgent = true
        return plan
    end
    -- A capable mounted caster can help when there is no spell to deliver at range.
    local function ready_for_contact(r)
        local s=r.s
        return not (s.reach_spell or r.flying or r.wavering or s.no_melee or s.fixed or s.arty)
            and (not s.mage or r.strength>.5)
            and (s.melee or (s.single and s.damage+s.ap_damage>110))
    end
    -- Vulnerable casters seek cover behind the nearest infantry.
    local function plan_cover(rec, field)
        if field.short_line and ready_for_contact(rec) then return end
        if not rec.s.soft or (rec.s.large and not rec.s.reach_spell and rec.strength>.45
            and rec.s.damage+rec.s.ap_damage>180) then return end
        -- A strong mount can stay in contact while the line still stands.
        if rec.s.large and not rec.s.reach_spell and rec.strength>.5
            and rec.s.damage+rec.s.ap_damage>240 and field.ours.melee>=2 then return end
        if rec.flying then
            local air_threat = rec.fighting
            if not air_threat then
                for _, e in ipairs(field.standing) do
                    if e.flying and general_dist(rec, e) < C.caster_room then air_threat = true; break end
                end
            end
            if not air_threat then return end
        elseif not rec.fighting then
            if rec.threat_dist >= C.caster_room then return end
            if field.front > -9999 and rec.along <= field.front - 20 and rec.threat_dist >= 25 then return end
        end
        local best, best_dist = nil, 9999
        for _, friend in ipairs(field.friends) do
            local s = friend.s
            if not (friend.routing or s.shooter or s.arty or s.mage or s.single or s.flanker)
                and general_dist(rec, friend) < best_dist then
                best, best_dist = friend, general_dist(rec, friend)
            end
        end
        local x, z = rec.x - field.ax * C.caster_room, rec.z - field.az * C.caster_room
        if best then x, z = best.x - field.ax * C.caster_setback, best.z - field.az * C.caster_setback end
        if math.abs(x - rec.x) + math.abs(z - rec.z) < 12 then return end
        local plan = move(x, z, true)
        plan.urgent = true
        return plan
    end
    -- Cavalry does its damage in the charge, so it rides out and comes again: out once the
    -- impact is spent, clear of whatever else stands about, then straight back in. Not from
    -- a unit about to break, not from shooters it is cutting down, and not on blown horses.
    local function plan_breakoff(rec, field)
        local s = rec.s
        local e, since = rec.nearest, fight_since[rec.id]
        -- Do not pull a cavalry group through a dense fight to reset its charge.
        if #field.managed>=5 and (field.fights>=2 or (e and e.held and e.held>1)) then return end
        if not (s.shock and s.flanker) or s.single or not e or not since then return end
        if e.s.shooter or e.s.arty or e.routing or e.wavering or e.strength < .3 then return end
        if now() - since < (e.s.spear and C.charge_hold / 2 or C.charge_hold) then return end
        if now() - (broke_at[rec.id] or -C.charge_gap) < C.charge_gap then return end
        local fatigue = rec.u:fatigue_state()
        if fatigue == 'threshold_very_tired' or fatigue == 'threshold_exhausted' then return end
        local spread = math.max(1, rec.nearest_dist)
        local bx, bz = (rec.x - e.x) / spread, (rec.z - e.z) / spread
        -- Straight back if that is clear, else half left or half right.
        for _, turn in ipairs({0, 40, -40}) do
            local angle = math.rad(turn)
            local ux = bx * math.cos(angle) - bz * math.sin(angle)
            local uz = bx * math.sin(angle) + bz * math.cos(angle)
            local x, z = rec.x + ux * C.breakoff, rec.z + uz * C.breakoff
            local clear = true
            for _, other in ipairs(field.standing) do
                if other ~= e and general_dist({x=x, z=z}, other) < 25 then clear = false; break end
            end
            if clear and rec.u:can_reach_position(ground(x, z)) then
                broke_at[rec.id] = now()
                jobs[rec.id] = {kind='cycle', state='out', target=e.id, x=x, z=z, since=now()}
                local plan = move(x, z, true)
                plan.target, plan.urgent = e.id, true
                return plan
            end
        end
    end
    -- A wavering unit holding one enemy is relieved by a fresh one close by and pulls back
    -- to steady, as a player rotates his line. Not a hero, and not what would only run anyway.
    local function plan_rotate(rec, field)
        local s = rec.s
        if not (rec.fighting and rec.wavering) or s.single or s.lord or s.arty or rec.strength < C.rotate_min then return end
        if now() - (rotated_at[rec.id] or -C.rotate_gap) < C.rotate_gap then return end
        local foe, contacts = nil, 0
        for _, e in ipairs(field.standing) do
            if e.fighting and general_dist(rec, e) < 20 then
                contacts = contacts + 1
                if not foe or general_dist(rec, e) < general_dist(rec, foe) then foe = e end
            end
        end
        if contacts ~= 1 then return end
        local relief, best = nil, C.rotate_relief
        for _, f in ipairs(field.managed) do
            local fs = f.s
            if f ~= rec and not (f.fighting or f.wavering or jobs[f.id]) and f.strength >= .5
                and not (fs.shooter or fs.arty or fs.soft or fs.lord) and can_melee(f, foe) and ctx.can_order(f) then
                local d = general_dist(f, foe)
                if d < best then relief, best = f, d end
            end
        end
        if not relief then return end
        local time = now()
        rotated_at[rec.id] = time
        jobs[relief.id] = {kind='relieve', target=foe.id, started=time}
        jobs[rec.id] = {kind='rotate', since=time, started=time}
        ctx.jot('rotate', 'unit', rec.id, 'key', s.key, 'relief', relief.id, 'foe', foe.id)
        local spread = math.max(1, general_dist(rec, foe))
        local ux, uz = (rec.x - foe.x) / spread - field.ax, (rec.z - foe.z) / spread - field.az
        local length = math.max(.1, math.sqrt(ux * ux + uz * uz))
        local plan = move(rec.x + ux / length * C.rotate_back, rec.z + uz / length * C.rotate_back, true)
        plan.urgent = true
        return plan
    end

    -- Manoeuvres ---------------------------------------------------------------------
    -- Along a path of waypoints. Nil once the path is walked.
    local function next_point(rec, job)
        local point = job.path[job.step]
        if point and (general_dist(rec, point) < 15 or (rec.u:is_idle() and now() - job.since > 1500)) then
            job.step, job.since = job.step + 1, now()
            point = job.path[job.step]
        end
        return point
    end
    local function job_cycle(rec, field, job)
        local time = now()
        if job.state == 'out' then
            local arrived = general_dist(rec, job) < 15 or (rec.u:is_idle() and time - job.since > 1500)
            if not arrived and time - job.since < C.ride_out then return KEEP end
            job.state, job.since = 'turn', time
        end
        -- Back in contact: the charge has landed, and its impact is counted from now.
        if rec.fighting and time - job.since > 500 then
            jobs[rec.id], fight_since[rec.id] = nil, time
            return KEEP
        end
        local e = field.by_id[job.target]
        if not e or e.routing then jobs[rec.id] = nil; return end
        return melee_order(rec, e, true)
    end
    local function job_path(rec, field, job)
        local e = field.by_id[job.target]
        if not e or e.routing then jobs[rec.id] = nil; return end
        if job.press then
            if job.step>1 and job.path[job.step] and e.s.arty and not rec.fighting
                and general_dist(rec,e)<125 and lane_open(rec,e,field.standing) then
                job.step=#job.path+1
            end
            local point=job.path[job.step] or e
            local d=general_dist(rec,point)
            -- A fast regiment can pass a waypoint between observations.
            -- Advance only if the next segment is clear and we have
            -- actually moved past the turn, not just drifted away.
            if point~=e and job.tracked_step==job.step and job.best<25 and d>job.best then
                local following=job.path[job.step+1] or e
                if general_dist(rec,following)<general_dist(point,following)
                    and lane_open(rec,following,field.standing) then
                    job.step,job.since=job.step+1,now()
                    point,d=following,general_dist(rec,following)
                end
            end
            if job.tracked_step~=job.step or d<job.best-5 then
                job.tracked_step,job.best,job.progress=job.step,d,now()
            end
            -- Give up a blocked route. An engaged horse regiment cannot
            -- simply pass through an enemy by repeating the same order.
            if general_dist(rec,e)>25 and (now()-job.progress>C.stall_limit
                or (rec.fighting and now()-math.max(job.started,fight_since[rec.id])>=C.charge_hold)
                or (point~=e and not rec.u:can_reach_position(ground(point.x,point.z)))) then
                raid_retry[rec.id],jobs[rec.id]=now()+C.charge_gap,nil
                ctx.jot('disengage','unit',rec.id,'target',e.id)
                if not rec.fighting then return {kind='halt',urgent=true} end
                if rec.nearest and rec.nearest_dist<25 and can_melee(rec,rec.nearest) then
                    return melee_order(rec,rec.nearest,true)
                end
                return
            end
        end
        if rec.fighting then
            -- A raid that has reached its mark finishes the kill; one that brushed into
            -- something else keeps the mission and pushes on (clearing here re-issued a raid
            -- every tick and thrashed the riders).
            if job.kind == 'raid' then
                if general_dist(rec, e) < 25 and (not job.press or
                    (plans[rec.id] and plans[rec.id].kind=='attack' and plans[rec.id].target==e.id)) then return KEEP end
                return melee_order(rec, e, true)
            end
            jobs[rec.id] = nil
            return
        end
        -- Stay on the mark while close; otherwise drop and do not re-queue this rider soon.
        if job.kind == 'raid' and rec.strength < C.raid_min_hp then
            if general_dist(rec, e) < 50 then return melee_order(rec, e, true) end
            jobs[rec.id] = nil
            return
        end
        -- Going round only makes sense while our men hold the target.
        local point = (job.kind == 'raid' or e.fighting) and next_point(rec, job)
        if point then
            local plan = move(point.x, point.z, true)
            plan.target = e.id
            return plan
        end
        return melee_order(rec, e, true)
    end
    local function job_rotate(rec, job)
        if rec.wavering or now() - job.since < 8000 then return KEEP end
        jobs[rec.id] = nil
    end
    local function job_relieve(rec, field, job)
        local e = field.by_id[job.target]
        if not e or e.routing or rec.fighting then jobs[rec.id] = nil; return end
        return melee_order(rec, e, true)
    end
    local function run_job(rec, field)
        local job = jobs[rec.id]
        if not job then return end
        -- Raids are long rides; a 60s cut re-issued them every tick after the first minute.
        local life = job.kind == 'raid' and 180000 or 60000
        if job.started and now() - job.started > life then jobs[rec.id] = nil; return end
        if job.kind=='detour' then
            local e=field.by_id[job.target]
            local safe=field.full_line and rec.nearest_dist>20
                or (rec.nearest_dist>=35 and not field.emergency and phase=='battle')
            if safe and e and not e.routing and not rec.fighting and not rec.s.fixed
                and now()-job.started<(field.clear_path and 24000 or field.full_line and 18000 or C.detour_limit)
                and general_dist(rec,job)>8 and rec.u:can_reach_position(ground(job.x,job.z)) then
                return move(job.x,job.z,true)
            end
            jobs[rec.id]=nil
            return
        end
        if job.kind == 'cycle' then return job_cycle(rec, field, job) end
        if job.kind == 'flank' or job.kind == 'raid' then return job_path(rec, field, job) end
        if job.kind == 'rotate' then return job_rotate(rec, job) end
        if job.kind == 'relieve' then return job_relieve(rec, field, job) end
        jobs[rec.id] = nil
    end
    -- From the front a flanker would ride straight into the line, so it goes round first:
    -- to the side, then square behind, then in. Only worth it when not already close.
    local function flank_path(rec, e, field)
        if rear_of(rec, e) >= .5 or general_dist(rec, e) < 80 then return end
        local angle = math.rad(e.facing)
        local fx, fz = math.sin(angle), math.cos(angle)
        local sx, sz = fz, -fx
        local side = (rec.x - e.x) * sx + (rec.z - e.z) * sz >= 0 and 1 or -1
        local x = e.x + sx * side * C.flank_reach - fx * 15
        local z = e.z + sz * side * C.flank_reach - fz * 15
        if not rec.u:can_reach_position(ground(x, z)) then return end
        local path = {{x=x, z=z}}
        local rx, rz = e.x - fx * 35 + (x - e.x) * .2, e.z - fz * 35 + (z - e.z) * .2
        local clear = rec.u:can_reach_position(ground(rx, rz))
        for _, other in ipairs(field.standing) do
            if other ~= e and not other.fighting and general_dist({x=rx, z=rz}, other) < 25 then clear = false end
        end
        if clear then path[2] = {x=rx, z=rz} end
        return path
    end
    -- Round the nearer end of their line: level with its front, then on to the depth of the
    -- target, then in along the back of it.
    local function raid_route(rec, e, field)
        if lane_open(rec, e, field.standing) then return {} end
        local lo, hi = FAR, -FAR
        for _, o in ipairs(field.standing) do
            if o ~= e and not o.flying and not stands_off(o) and o.along <= e.along + 10 then
                local lat = lateral(field, o)
                lo, hi = math.min(lo, lat), math.max(hi, lat)
            end
        end
        if lo > hi then return end
        local mine = lateral(field, rec)
        local lat = mine - lo < hi - mine and lo - C.wing_margin or hi + C.wing_margin
        local function at(depth)
            return {x=field.cx + field.ax * depth + field.az * lat, z=field.cz + field.az * depth - field.ax * lat}
        end
        local route, from = {at(field.enemy_front - 15), at(e.along)}, rec
        for _, point in ipairs(route) do
            if not lane_open({x=from.x, z=from.z, s=rec.s}, point, field.standing)
                or not rec.u:can_reach_position(ground(point.x, point.z)) then return end
            from = point
        end
        if not lane_open({x=from.x, z=from.z, s=rec.s}, e, field.standing) then return end
        return route
    end

    -- Shooting -----------------------------------------------------------------------
    local function in_range(rec, e)
        return (rec.long_shot or general_dist(rec,e)<=rec.s.reach*1.05) and rec.u:unit_in_range(e.u)
    end
    -- Engine unit_in_range stays false under a stale move order (21:27: gap 9, full quivers
    -- until 219s). Idle companies inside geometric range are allowed to take the shot.
    local function ranged_ok(rec, e)
        if general_dist(rec,e)>rec.s.reach*1.05 then return rec.long_shot and rec.u:unit_in_range(e.u) end
        if rec.u:unit_in_range(e.u) then return true end
        return rec.u:is_idle() and not rec.fighting
    end
    -- Relax friendly-fire restrictions independently of physical line of sight.
    local function clear_shot(rec, e, field)
        return ranged_ok(rec, e) and (field.free_fire or safe_shot(rec, e, field.friends))
    end
    -- Is something in range that may not be shot at? Better no shot than a shot in the back.
    -- Arcing foot bows shoot into melees; only flat shot / guns hold for an angle.
    local function tied_up(rec, field)
        if not (rec.s.direct or rec.s.arty) then return false end
        for _, e in ipairs(field.standing) do
            if in_range(rec, e) and not clear_shot(rec, e, field) then return true end
        end
        return false
    end
    -- Men on foot walk after whatever they are told to shoot, and stop shooting to do it. So
    -- what rides past is left to fire at will, and a target that has gone quiet for no reason
    -- the script can see (a hill, most likely) is given up on for a while.
    local function steady_shot(rec, e, field)
        if (ignored[rec.id .. ':' .. e.id] or 0) > now() then return false end
        if not rec.s.mobile_shooter and not rec.s.guard and e.pace >= C.fast_target then return false end
        return clear_shot(rec, e, field)
    end
    -- Permission to shoot through our formation does not guarantee
    -- physical line of sight. Require a full reload with no ammunition
    -- spent before temporarily looking for a clearer firing position.
    local blocked_shots={}
    local function check_free_fire(r,f)
        local old,t=plans[r.id],now()
        if not f.free_fire or not f.formation or not r.s.direct or r.fighting or r.flying or r.s.fixed then
            blocked_shots[r.id]=nil
            return
        end
        local ammo=r.u:ammo_left()
        local p=blocked_shots[r.id]
        local aiming=old and old.kind=='attack' and old.ranged and r.nearest_dist<=r.s.reach
        if not p or p.ammo~=ammo or (not aiming and t>p.until_at) then
            p={since=t,ammo=ammo,until_at=0}
            blocked_shots[r.id]=p
        end
        if aiming and t-p.since>=math.max(12000,(r.s.reload or 0)*1200) then
            p.until_at,p.since=t+27000,t
        end
        r.stalled=t<p.until_at
    end
    -- The usual target review is separate from the permission to
    -- reposition on a blocked shot. In unrestricted mode allow slow
    -- guns to finish reloading before either intervention.
    local function note_silence(rec,field)
        local old, time = plans[rec.id], now()
        if not (old and old.kind == 'attack' and old.ranged) then
            shots[rec.id] = nil
            return
        end
        local ammo, kills = rec.u:ammo_left(), rec.u:number_of_enemies_killed()
        local last = shots[rec.id]
        if not last or last.target ~= old.target or last.ammo ~= ammo or last.kills ~= kills then
            shots[rec.id] = {target=old.target, ammo=ammo, kills=kills, at=time}
        elseif time - last.at >= math.max(C.silent_limit, (field.free_fire and rec.s.reload or 0)*1200) then
            ignored[rec.id .. ':' .. old.target] = time + C.silent_skip
            shots[rec.id] = nil
            ctx.jot('silent', 'unit', rec.id, 'key', rec.s.key, 'target', old.target)
        end
    end
    -- A current shot may persist through a brief change in relative priority;
    -- a lost firing solution can never reserve a target.
    local function choose_shot(rec, field, allowed, hold_ms)
        local best,score=nil,0
        local old=plans[rec.id]
        for _,e in ipairs(field.standing) do
            if allowed(rec,e,field) then
                local count=field.fire[e.id] or 0
                local v=focused(shot_worth(rec,e,field),e,count)/(1+general_dist(rec,e)/400)
                if intercept(e) then v=v*1.45 end
                if e.held and e.held<=2 and not rec.s.arty and (e.s.large or (field.free_fire and not field.formation)) then v=v*2.5 end
                if not rec.s.arty and not e.s.shooter and e.s.single and e.s.large then v=v*1.8 end
                if e.strength<.55 then v=v*2 end
                if field.counterattack and e.near<70 and not rec.s.arty then v=v*3 end
                if field.heavy_guns or (field.formation and (field.free_fire or rec.s.extended) and field.ours.shooters*2>=#field.managed) then
                    local value=math.max(0.2,1-e.s.armour*.005)*(1-e.s.block/100)
                    -- Prefer an exposed high-output regiment over a
                    -- long-ranged single entity with a very slow reload.
                    local weight=(blows(e,rec)+1.6*fire_pressure(e))
                        /(e.s.hp*e.s.initial*math.max(.1,e.strength-.15))
                    v=v^0.3*weight^.9*value/(1+e.near/180)
                elseif field.cover_fire then
                    local value=math.max(0.2,1-e.s.armour*.006)*(1-e.s.block/100)
                    local weight=blows(e,rec)/toughness(e)
                    if e.s.shooter or e.s.arty then weight=weight+e.worth/toughness(e)*.15 end
                    v=v^.45*weight^.85*value/(1+e.near/40)
                end
                if old and old.ranged and old.target==e.id and count<C.focus_cap then
                    v=v*(now()-(old.since or 0)<hold_ms and 3 or C.stick)
                end
                -- Prefer an open line if two shots are available. Still
                -- shoot through friendly ranks unless repeated attempts
                -- have failed to spend any ammunition.
                if field.formation and field.free_fire then
                    if rec.s.direct and not rec.flying and not rec.s.arty and line_blocked(rec,e,field.friends) then
                        v=v*(rec.stalled and 0 or rec.s.extended and .05 or .12)
                    elseif rec.s.arty and e.near<C.safe_gap and not (e.s.single and e.s.large) then
                        v=v*0.15
                    end
                end
                if v>score then best,score=e,v end
            end
        end
        if best then field.fire[best.id]=(field.fire[best.id] or 0)+1 end
        return best
    end
    -- Keep within reach of the fight, but behind the men doing it.
    local function close_in(rec, field, reach, setback)
        local e, old = rec.nearest, plans[rec.id]
        if not e or rec.nearest_dist <= reach or rec.s.fixed then return end
        if old and old.kind == 'move' and not rec.u:is_idle() then return KEEP end
        local room = rec.nearest_dist - reach + 5
        local ux, uz = (e.x - rec.x) / rec.nearest_dist, (e.z - rec.z) / rec.nearest_dist
        local x, z = rec.x + ux * room, rec.z + uz * room
        if field.front > -9999 then
            local ahead = (x - field.cx) * field.ax + (z - field.cz) * field.az - (field.front - (setback or 8))
            if ahead > 0 then x, z = x - field.ax * ahead, z - field.az * ahead end
        end
        -- Well behind the men it runs: the best moment for a spell is before they meet.
        if math.abs(x - rec.x) + math.abs(z - rec.z) >= 12 then
            return move(x, z, field.front > -9999 and field.front - rec.along > 60)
        end
    end
    -- First try a short sidestep. Check the projected lane from the
    -- proposed position, ignoring only the shooter's own previous spot.
    local function clear_lane_at(rec, field, pos)
        if rec.threat and general_dist(pos,rec.threat)<=38 then return false end
        for _,r in ipairs(field.friends) do
            if r.id~=rec.id and not r.routing and general_dist(r,pos)<13 then return false end
        end
        for _,target in ipairs(field.standing) do
            local d=general_dist(pos,target)
            if d<rec.s.reach*.98 and d>18 and not line_blocked(pos,target,field.friends) then
                return rec.u:can_reach_position(ground(pos.x,pos.z))
            end
        end
        return false
    end
    local function find_angle(rec, field)
        local old, e = plans[rec.id], rec.nearest
        if rec.s.fixed or not e then return end
        if (field.lanes or rec.stalled) and rec.s.direct and not (rec.fighting or rec.flying or rec.s.arty)
            and rec.nearest_dist>20 and (rec.stalled or not field.free_fire) and not exhausted(rec) then
            if old and old.lane and now()-old.at<6000 and not rec.u:is_idle() then return KEEP end
            local sign=lateral(field,rec)>=0 and 1 or -1
            local tx,tz=(e.x-rec.x)/rec.nearest_dist,(e.z-rec.z)/rec.nearest_dist
            for _,step in ipairs({25,50,90}) do
                for side=1,2 do
                    local x=rec.x+tz*sign*step+tx*step*.3
                    local z=rec.z-tx*sign*step+tz*step*.3
                    if clear_lane_at(rec,field,{x=x,z=z,id=rec.id}) then
                        local order=move(x,z,true)
                        order.lane=true
                        return order
                    end
                    sign=-sign
                end
            end
        end
        if not field.lanes and old and old.kind=='move' and not rec.u:is_idle() then return KEEP end
        -- Range upgrades should not turn a short sidestep into a trip
        -- across the entire battlefield.
        local sx, sz = field.az, -field.ax
        local side = (rec.x - e.x) * sx + (rec.z - e.z) * sz >= 0 and 1 or -1
        local reach, angle = role_range(rec.s) * .75, math.rad(C.flank_shot)
        local x = e.x + sx * side * reach * math.sin(angle) - field.ax * reach * math.cos(angle)
        local z = e.z + sz * side * reach * math.sin(angle) - field.az * reach * math.cos(angle)
        if rec.threat and general_dist({x=x, z=z}, rec.threat) < 40 then return end
        if rec.u:can_reach_position(ground(x, z)) then return move(x, z, field.lanes or false) end
    end
    -- Horse archers and the like ride down the routed with arrows.
    local function prey_for(rec, field)
        if rec.s.high then return end
        local best, best_score = nil, 0
        for _, e in ipairs(field.enemies) do
            local distance = general_dist(rec, e)
            if e.routing and not e.shattered and (field.fire[e.id] or 0) == 0 and distance <= C.hunt_reach
                and rec.s.speed >= e.s.speed * 1.05 and lane_open(rec, e, field.standing) then
                local score = (100 + e.worth) / (1 + distance / 60)
                if score > best_score then best, best_score = e, score end
            end
        end
        if best then field.fire[best.id] = (field.fire[best.id] or 0) + 1 end
        return best
    end

    -- What a unit does with nothing to strike ---------------------------------------
    -- Keeps the deployed formation: everyone advances to the same line relative to the
    -- infantry anchor; shooters a step behind it, riders not ahead of it.
    local function plan_march(rec, field)
        if lagging(rec, field) then
            if not field.march and not rec.u:is_idle() then return end
            local catch_up = field.front - rec.along - C.contact
            return move(rec.x + field.ax * catch_up, rec.z + field.az * catch_up, true)
        end
        local room = field.gap - C.contact
        if not field.march or room < C.short_step or rec.s.fixed then return end
        local pace = field.march_run and field.run_pace or field.pace
        local step = math.min(room, math.max(30, math.min(130, pace * C.march_seconds)))
        if field.our_shots>0 and field.gap<=C.march_run_gap then step=math.min(65,step) end
        local base = (field.line_anchor > -9999 and field.line_anchor) or (field.front > -9999 and field.front) or rec.along
        local slot = march_slot[rec.id]
        if slot == nil then
            local s = rec.s
            if field.infantry == 0 then slot = 0
            elseif s.shooter or s.mage then slot = math.min(-25, rec.along - base)
            elseif s.flanker or s.fly or s.single then slot = math.min(0, rec.along - base)
            else slot = 0 end
            march_slot[rec.id] = slot
        end
        local wanted = math.min(field.enemy_front - C.contact + math.min(0, slot), base + step + slot)
        local delta = wanted - rec.along
        if delta < C.short_step then return end
        local width = rec.u:ordered_width()
        -- Narrow an overextended formation on approach. Leave room for
        -- the neighbouring regiment and preserve the original order of files.
        local drift=0
        if #field.managed>=5 and field.gap>150 then
            local wing=lateral(field,rec)
            local spread=field.enemy_artillery and 7 or (#field.managed>=12 and 2.5 or 4)
            local span=math.max(24,#field.managed*spread)
            if math.abs(wing)>span then
                drift=(wing<0 and 1 or -1)*math.min(delta*1.5,math.abs(wing)-span)
            end
        end
        return move(rec.x + field.ax * delta + field.az*drift, rec.z + field.az * delta - field.ax*drift,
            field.march_run and not exhausted(rec),
            general_bearing(field.ax, field.az), width and width > 0 and width or nil)
    end
    -- Orders from before a change of doctrine would otherwise walk on.
    local function stop_running(rec)
        local old = plans[rec.id]
        if old and old.kind ~= 'halt' and not rec.u:is_idle() then return {kind='halt'} end
    end
    -- A leader with nothing it wins stays close to its men, where its aura counts.
    local function near_the_fight(rec, field)
        local nearest, nearest_dist = nil, 9999
        for _, friend in ipairs(field.friends) do
            if friend.fighting and friend ~= rec and general_dist(rec, friend) < nearest_dist then
                nearest, nearest_dist = friend, general_dist(rec, friend)
            end
        end
        if nearest and nearest_dist > 30 then return move(nearest.x - field.ax * 20, nearest.z - field.az * 20, true) end
    end
    -- Out of the way, close enough to matter.
    local function plan_reserve(rec, field)
        local behind, old = field.front - rec.along, plans[rec.id]
        if field.front > -9999 and behind > 120 then
            if old and old.kind == 'move' and not rec.u:is_idle() then return KEEP end
            local up = behind - 70
            return move(rec.x + field.ax * up, rec.z + field.az * up, false)
        end
        return KEEP
    end


    -- Separate availability, fire control and movement. A move can never
    -- masquerade as an effective volley when voting for a sector tactic.
    local function fire_control(r,f)
        local s,old=r.s,plans[r.id]
        if s.arty and s.no_shoot then return cease_fire(r) or KEEP end
        if s.arty and r.u:ammo_left()==0 then return KEEP end
        -- A gun on a monster or a mounted character does not always make
        -- standing back optimal. Preserve the range of genuine batteries.
        local e=r.nearest
        if e and not (s.arty or s.fixed or s.reach_spell or r.flying or r.wavering)
            and (s.single or (s.large and s.melee)) and phase=='battle'
            and r.nearest_dist<140 and can_melee(r,e) and r.strength>.45
            and s.damage+s.ap_damage>110 and (s.reach<300 or r.nearest_dist<95 or e.held)
            and (e.fighting or r.nearest_dist<65 or combat_edge(r,e)>=1)
            and not (s.large and e.s.spear and not e.fighting and r.nearest_dist>=32)
            and (not s.lord or combat_edge(r,e)>=.7 or e.held) then
            ctx.hold_fire(r,false)
            return melee_order(r,e,true)
        end
        -- A mobile missile wing can open the distance before contact if
        -- the line still has troops to cover it. Do not abandon a fixed position.
        if not (s.arty or s.hybrid or s.fixed or r.flying or s.single)
            and phase=='battle' and r.threat and not r.threat.fighting
            and r.threat_dist<58 and r.threat_dist>35 and s.reach>100
            and s.speed>r.threat.s.speed*1.08 and f.ours.foot>0 then
            local d=r.threat_dist
            local dx,dz=(r.x-r.threat.x)/d,(r.z-r.threat.z)/d
            local x,z=r.x+dx*40-f.ax*15,r.z+dz*40-f.az*15
            if r.u:can_reach_position(ground(x,z)) then return move(x,z,true) end
        end
        -- Do not strand the shorter-ranged regiments while both sides'
        -- batteries exchange fire. Bring low-output platforms into support
        -- only when no melee threat can close immediately.
        if f.formation=='barrage' and not s.extended and r.nearest
            and not (s.fixed or s.arty or r.fighting or r.wavering or s.reach_spell)
            and r.nearest_dist>=85 and r.threat_dist>90 and (f.foes.shooters*2>=#f.standing or f.finish)
            and (not s.single or (fire_pressure(r)<40 and r.strength>.55)) then
            local e=r.nearest
            local goal=s.single and 100 or s.reach*0.95
            if r.nearest_dist>goal+12 then
                local k=math.min(r.nearest_dist-goal,125)/r.nearest_dist
                local x,z=r.x+(e.x-r.x)*k,r.z+(e.z-r.z)*k
                if r.u:can_reach_position(ground(x,z)) then return move(x,z,true) end
            end
        end
        if not s.arty then
            local retreat=not s.hybrid and (f.infantry>0 or (r.threat and r.threat.s.speed<s.speed)) and back_away(r,f)
            if retreat then return retreat end
        end
        -- Keep short-range skirmishers close to the main fight even
        -- if a range modifier allows an isolated shot much earlier.
        if f.formation and s.extended and s.harasser and s.flanker and s.nominal<110 and not r.fighting
            and not (r.nearest and r.u:unit_in_range(r.nearest.u))
            and s.speed>=7 and not r.flying and r.nearest and r.nearest_dist>110 and r.threat_dist>100
            and r.strength>.5 and not r.wavering and not s.fixed and not exhausted(r) then
            local d=math.min(70,r.nearest_dist-100)/r.nearest_dist
            local x,z=r.x+(r.nearest.x-r.x)*d,r.z+(r.nearest.z-r.z)*d
            if r.u:can_reach_position(ground(x,z)) then return move(x,z,true) end
        end
        check_free_fire(r,f)
        note_silence(r,f)
        local target=choose_shot(r,f,steady_shot,C.shooter_hold)
        local blocked=not target and tied_up(r,f)
        ctx.hold_fire(r,blocked)
        if r.stalled and not target and not s.arty and phase~='hold' and r.threat_dist>35 then
            local retry=find_angle(r,f)
            if retry then return retry end
        end
        if target then
            r.solution=target
            local o=attack(target,false,true)
            if old and old.kind=='move' then o.urgent=true end
            return o
        end
        if blocked then return cease_fire(r) or (not s.arty and find_angle(r,f)) or KEEP end
        if s.arty then
            if f.cover_fire and not s.fixed and s.reach>=120 and r.nearest
                and r.nearest_dist>s.reach+30 and r.threat_dist>100 and not r.fighting then
                local d=r.nearest_dist
                local step=math.min(d-.88*s.reach,125)
                local x,z=r.x+(r.nearest.x-r.x)*step/d,r.z+(r.nearest.z-r.z)*step/d
                if r.u:can_reach_position(ground(x,z)) then return move(x,z,true) end
            end
            return cease_fire(r) or KEEP
        end
        local runner=s.mobile_shooter and phase~='hold' and prey_for(r,f)
        if runner then return attack(runner,true,true) end
        local stop=not s.mobile_shooter and cease_fire(r)
        if stop then return stop end
        if phase=='hold' then return stop_running(r) or KEEP end
        if not r.nearest then return plan_march(r,f) or KEEP end
        if r.nearest_dist<=s.reach then
            if old and old.kind=='move' then return {kind='halt',urgent=true} end
            if ignored[r.id..':'..r.nearest.id] and ignored[r.id..':'..r.nearest.id]>now() then
                return find_angle(r,f) or KEEP
            end
            return KEEP
        end
        -- March to firing range, not to the melee target. Stay behind the
        -- nearest friendly screen unless it has already stopped short.
        if s.fixed then return KEEP end
        if f.gap>math.max(300,s.reach+110) and phase=='advance' then return plan_march(r,f) or KEEP end
        local d=r.nearest_dist
        local step=math.min(d-.92*s.reach,110)
        local screen=f.front
        if screen>-9999 and f.infantry>0 and phase=='advance' then
            step=math.min(step,math.max(12,screen-r.along+math.min(55,f.gap-C.contact)-20))
        end
        local x=r.x+(r.nearest.x-r.x)*step/d
        local z=r.z+(r.nearest.z-r.z)*step/d
        local running=(phase=='battle' or f.gap<200) and d>s.reach+30 and not exhausted(r)
        local wing=lateral(f,r)
        if #f.managed>=5 and math.abs(wing)>35 and d>s.reach+20 then
            -- Do not spend more distance on lateral drift than on closing.
            local drift=math.min(step,85,math.abs(wing))*(wing>0 and -1 or 1)
            x,z=x+drift*f.az,z-drift*f.ax
        end
        if r.u:can_reach_position(ground(x,z)) then return move(x,z,running) end
        return find_angle(r,f) or KEEP
    end

    -- A stable lateral axis prevents wholesale regrouping when a straggler
    -- crosses the army centroid. Sector positions still translate with it.
    local function sectors(f,ready)
        direction=direction or {x=f.ax,z=f.az}
        if f.ax*direction.x+f.az*direction.z<.35 then
            direction,sector_state={x=f.ax,z=f.az},{}
        end
        local groups={}
        for k=-1,1 do
            groups[k]={key=k,count=0,contact=0,ready=0,fire=0,risk=0,foes=0,power=0,
                enemy_power=0,enemy_fire=0,range=FAR,horse=0,under=0}
        end
        local function sector(r)
            local x=(r.x-f.cx)*direction.z-(r.z-f.cz)*direction.x
            return groups[x < -C.sector_width/2 and -1 or x>C.sector_width/2 and 1 or 0]
        end
        for _,e in ipairs(f.standing) do
            local g=sector(e)
            e.group=g
            g.foes,g.enemy_power=g.foes+1,g.enemy_power+e.worth
            if e.s.has_ammo and e.u:ammo_left()~=0 and not e.fighting then
                g.enemy_fire=g.enemy_fire+e.worth*math.min(2,e.s.reach/150)
            end
            if intercept(e) then g.risk=g.risk+1 end
        end
        for _,r in ipairs(ready) do
            local g=sector(r)
            -- Keep supporting batteries with their nearest rank, even when
            -- the centroid lies between two neighbouring archers.
            if r.role=='shooter' or r.role=='arty' then
                local distance=65
                for _,ally in ipairs(ready) do
                    if ally.role=='line' then
                        local d=general_dist(ally,r)
                        if d<distance then distance,g=d,sector(ally) end
                    end
                end
            end
            r.group=g
            g.count,g.power=g.count+1,g.power+r.worth
            if r.role=='cavalry' then g.horse=g.horse+1 end
            if r.fighting and r.role=='line' then g.contact=g.contact+1 end
            if r.shot_at then g.under=g.under+1 end
            if r.role=='line' or r.role=='hero' then g.range=math.min(g.range,r.threat_dist) end
            if r.solution and r.u:unit_in_range(r.solution.u) then
                g.ready=g.ready+1
                g.fire=g.fire+r.worth*math.min(2,r.s.reach/150)
            end
            if r.s.has_ammo then
                local ammo=r.u:ammo_left()
                if previous_ammo[r.id] and ammo<previous_ammo[r.id] then g.fired=true end
                previous_ammo[r.id]=ammo
            end
        end
        local t=now()
        local best,weight=nil,-1
        for k=-1,1 do
            local g=groups[k]
            local state=sector_state[k] or {since=t,last_fire=t,advance_until=0}
            sector_state[k]=state
            if g.fired then state.last_fire=t end
            if state.mode=='volley' and (t-state.last_fire>C.volley_silence or t-state.since>C.volley_max) then
                state.advance_until=t+C.advance_lock
            end
            local mode,score='advance',1
            local function offer(name,value)
                if name==state.mode and t-state.since<4000 then value=value*1.15 end
                if value>score then mode,score=name,value end
            end
            if phase=='hold' then offer('guard',8) end
            if g.contact>0 or g.range<50 then offer('engage',10) end
            if g.risk>0 then offer('intercept',16) end
            if (g.ready>=2 or (g.ready==1 and f.fire_edge and g.fire>=g.enemy_fire)) and g.contact==0 and g.range>65 and t>=state.advance_until
                and (g.fire>=g.enemy_fire*.9 or g.under==0) then
                offer('volley',4+math.min(3,g.fire/(100+g.enemy_fire)))
            end
            if g.horse>0 and g.foes>0 and f.line_fights>0 then offer('turn',3) end
            if state.mode~=mode then
                ctx.jot('sector','wing',k,'mode',mode,'ready',g.ready,'contact',g.contact)
                state.mode,state.since,state.last_fire=mode,t,t
            end
            g.mode=mode
            if mode=='volley' then f.stop_shoot=true end
            if mode=='turn' then f.outflank=true end
            -- Weight exposed ranged assets and local numerical superiority.
            local v=(g.power+500)/(g.enemy_power+500)+g.enemy_fire/(g.enemy_power+1)
            if g.foes>0 and g.count>0 and v>weight then best,weight=g,v end
        end
        if best and (not pressure or t-pressure_at>=10000 or groups[pressure].foes==0) then
            pressure,pressure_at=best.key,t
        end
        f.pressure=pressure
        f.assault=f.line_fights>0 and f.line_fights*10>=3*f.infantry
        f.free_charge=f.line_fights>0 or f.infantry==0 or (phase=='battle' and
            (t-phase_at>C.charge_wait or (f.under_fire>0 and f.fights>0) or f.no_line))
        f.wings=groups[-1].mode..'/'..groups[0].mode..'/'..groups[1].mode
    end
    local function pick_reserves(field)
        if reserves or phase ~= 'battle' then return end
        reserves = {}
        if #field.managed < C.reserve_size then return end
        local horse, foot
        for _, rec in ipairs(field.managed) do
            local s = rec.s
            if not (rec.fighting or jobs[rec.id] or s.shooter or s.arty or s.mage or s.single) then
                if s.flanker then
                    if not horse or s.speed > horse.s.speed then horse = rec end
                elseif not foot or rec.along < foot.along then
                    foot = rec
                end
            end
        end
        if horse then reserves[horse.id] = true end
        if foot then reserves[foot.id] = true end
    end
    local function reserves_for(f)
        pick_reserves(f)
        if not reserves or not next(reserves) then return end
        if f.fights>0 or f.under_fire>0 or now()-phase_at>C.reserve_time then reserves={}; return end
        for _,e in ipairs(f.standing) do
            if intercept(e) or e.wavering then reserves={}; return end
        end
    end
    local function raider(rec)
        -- Raid packs are multi-model cavalry / flyers. Heroes/monsters (role or single) and
        -- depleted formations stay with the line.
        -- Do not key off AIUF "large": shock horse is often large-tagged but still a pack.
        local s = rec.s
        if rec.role == 'hero' or rec.strength < C.raid_min_hp then return false end
        return (s.fly or (s.flanker and s.speed >= C.raid_speed))
            and not (s.lord or s.shooter or s.arty or s.soft or s.no_melee or s.single)
    end
    local function raid_worth(e)
        local t = e.s
        return (t.arty and 3 or t.soft and 2.5 or 2) * (e.aiming and 1.3 or 1) * e.worth ^ .25
    end
    -- Automatic field battles only. Assign the local screen BEFORE offering
    -- the remaining mobile units to the line or to the artillery hunt.
    local function live_gun(e)
        return (e.s.arty or (e.s.shooter and not e.s.mobile_shooter))
            and e.s.has_ammo and e.u:ammo_left()~=0
    end
    -- A flying charge may have no observable target before landing. When
    -- multiple wings close on a mixed battery, cover the bows with one
    -- infantry unit and the slower guns with one mounted unit. Stage near
    -- the threatened unit, so a passing rider cannot drag both guards out.
    local function screen_battery(f,ready)
        -- Once several line units are pinned, use the ordinary local
        -- interception instead of pulling more troops back to staging points.
        -- Keep at least two infantry units in front. A ranged majority
        -- needs its existing line intact, especially on obstructed ground.
        if not S.room_to_screen or f.line_fights>=2 or f.foes.fast<3 or f.ours.shooters<3
            or f.ours.artillery==0 or f.ours.foot<3 or f.ours.shooters*2>#f.managed then return end
        local threats={}
        for _,e in ipairs(f.standing) do
            local s=e.s
            if not (s.single or s.shooter or s.arty or e.wavering)
                and (s.flanker or s.fly or s.speed>=7) then threats[#threats+1]=e end
        end
        -- Only split the guard when the incoming wing outnumbers our
        -- mobile response and is at least as numerous as their foot line.
        if #threats<3 or #threats<=f.ours.fast or #threats<f.foes.foot then return end
        local covered
        for _,role in ipairs({'line','cavalry'}) do
            local victim,enemy,score,range=nil,nil,0,nil
            local mounted=role=='cavalry'
            for _,a in ipairs(f.managed) do
                if not a.routing and not a.flying and live_gun(a) and (a.s.arty or false)==mounted then
                    for _,e in ipairs(threats) do
                        local d=general_dist(a,e)
                        local aimed=e.observed_target==a.id
                        if d<(mounted and 300 or 250) and (not e.fighting or d<32)
                            and (aimed or d<95 or (e.pace>2 and rear_of(e,a)<.35)) then
                            local v=(aimed and 1.5 or 1)*(e.flying and 1.2 or 1)/(20+d)
                            if v>score then victim,enemy,score,range=a,e,v,d end
                        end
                    end
                end
            end
            if victim then
                local best,cost=nil,FAR
                for _,r in ipairs(ready) do
                    local j=jobs[r.id]
                    if r.role==role and not (r.fighting or r.wavering or exhausted(r)
                        or r.s.fixed or r.s.no_melee or r.s.single or r.strength<.45)
                        and (not j or j.kind=='escort' or j.kind=='flank') then
                        local near=general_dist(r,victim)
                        local v=near-(r.s.spear and 45 or 0)-(j and j.kind=='escort' and 50 or 0)
                        if near<(mounted and 180 or 150) and v<cost then best,cost=r,v end
                    end
                end
                if best then
                    local hit=range<55 and can_melee(best,enemy)
                    local plan=plan_brace(best,f)
                    if not plan and hit then
                        plan=melee_order(best,enemy,true)
                        plan.urgent=true
                    elseif not plan then
                        local offset=math.min(32,range*.5)/math.max(range,1)
                        local x,z=victim.x+(enemy.x-victim.x)*offset,victim.z+(enemy.z-victim.z)*offset
                        if (x-best.x)^2+(z-best.z)^2<15^2 then
                            plan=best.u:is_idle() and KEEP or {kind='halt'}
                        elseif best.u:can_reach_position(ground(x,z)) then
                            plan=move(x,z,true)
                        end
                    end
                    if plan then
                        local old=jobs[best.id]
                        if not old or old.cover~=victim.id or old.close~=hit or old.target~=enemy.id then
                            ctx.jot('guard','unit',best.id,'cover',victim.id,'target',enemy.id,'intercept',hit)
                        end
                        jobs[best.id]={kind='escort',cover=victim.id,target=enemy.id,close=hit}
                        best.duty,assigned[best.id]=plan,nil
                        covered=true
                    end
                end
            end
        end
        return covered
    end
    local function screen_backline(f,ready)
        if screen_battery(f,ready) then
            -- The rest of the line should help at the nearest contact,
            -- rather than piling onto the same incoming wing.
            f.short_line,f.pivot=true,true
            return
        end
        local victim,enemy,score,range=nil,nil,0,nil
        for _,a in ipairs(f.friends) do
            if not a.routing and not a.flying and live_gun(a) then
                for _,e in ipairs(f.standing) do
                    -- Lone lords and monsters need the existing group
                    -- response, not a single rider pulled out of the line.
                    if not (e.s.single or e.s.arty or e.s.shooter or e.wavering)
                        and (e.s.flanker or e.s.fly or e.s.speed>=7) then
                        local d=general_dist(a,e)
                        local radius=f.cross_range and 205 or C.escort_radius
                        if d<radius and (not e.fighting or d<32)
                            and (f.cross_range or (not e.held and e.observed_target==a.id
                                and d<75 and (f.under_fire>0 or d<35))) then
                            local v=a.power*(e.threatens_support and 1.5 or 1)/(18+d)
                            if v>score then victim,enemy,score,range=a,e,v,d end
                        end
                    end
                end
            end
        end
        if not enemy then return end
        -- A distant mounted wing warrants a screen, not a head-on chase.
        local close=range<=C.escort_radius
        local best,cost=nil,FAR
        for _,r in ipairs(ready) do
            local s,job=r.s,jobs[r.id]
            if (r.role=='cavalry' or (close and r.role=='line')) and not (s.no_melee or s.fixed
                or r.wavering or r.strength<.32 or exhausted(r)) and can_melee(r,enemy)
                and (not job or job.kind=='flank' or job.kind=='escort' or (range<50 and job.kind=='raid')) then
                local d=general_dist(r,enemy)
                local near=general_dist(r,victim)
                if (not r.fighting or d<22) and near<150 and (close or near<105)
                    and (not close or d<25 or lane_open(r,enemy,f.standing)) then
                    local value=(d+near*.45)/math.max(1,s.speed)
                    if s.spear and enemy.s.large then value=value*.65 end
                    if job and job.kind=='escort' and job.target==enemy.id then value=value*.5 end
                    if job and job.kind=='raid' then value=value+18 end
                    if value<cost then best,cost=r,value end
                end
            end
        end
        if not best then return end
        local plan
        if close then
            plan=plan_brace(best,f) or melee_order(best,enemy,true)
            plan.urgent=true
        else
            local x=victim.x+(enemy.x-victim.x)*40/range
            local z=victim.z+(enemy.z-victim.z)*40/range
            if not best.u:can_reach_position(ground(x,z)) then return end
            plan=move(x,z,true)
            if (x-best.x)^2+(z-best.z)^2<12^2 then
                plan=best.u:is_idle() and KEEP or {kind='halt'}
            end
        end
        local old=jobs[best.id]
        if not old or old.kind~='escort' or old.target~=enemy.id or old.close~=close then
            ctx.jot('escort','unit',best.id,'cover',victim.id,'target',enemy.id,'intercept',close)
        end
        jobs[best.id]={kind='escort',target=enemy.id,close=close}
        assigned[best.id],best.duty=nil,plan
        f.protected=true
    end

    -- Preserve contact briefly with a broken ranged unit already being
    -- run down. Never send a second unit after it or chase across a line.
    local function follow_break(f,ready)
        local t=now()
        for _,r in ipairs(ready) do
            local old,job=plans[r.id],jobs[r.id]
            local e=old and old.kind=='attack' and f.by_id[old.target]
            local continuing=job and job.kind=='pursue'
            if continuing then jobs[r.id]=nil end
            if not r.duty and e and e.routing and not e.shattered and live_gun(e)
                and (not job or job.kind=='raid' or job.kind=='pursue')
                and (raider(r) or (r.s.fly and not r.s.lord and r.strength>=.5))
                and not (f.emergency or r.fighting or r.wavering or r.s.shooter or exhausted(r))
                and can_melee(r,e) and r.s.speed>1.05*e.s.speed and r.nearest_dist>30
                and general_dist(r,e)<C.pursue_distance and lane_open(r,e,f.standing) then
                local since=pursued[e.id] or t
                pursued[e.id]=since
                if t-since<C.pursue_time and not f.pursuer then
                    if since==t then ctx.jot('pursue','unit',r.id,'target',e.id) end
                    jobs[r.id]={kind='pursue',target=e.id}
                    r.duty=melee_order(r,e,true)
                    f.pursuer=r.id
                else
                    r.duty={kind='halt',urgent=true}
                end
            elseif continuing and not r.fighting and (not e or e.routing) then
                r.duty={kind='halt',urgent=true}
            end
        end
    end

    -- Some batteries sit just behind a spear line. The usual square
    -- turn ends abreast of those spears. Check an approach from behind
    -- the battery on BOTH wings, including the last leg into contact.
    local function rear_route(r,e,f)
        local finish=lateral(f,e)
        local lo,hi=finish,finish
        local depth=e.along+C.wing_margin
        for _,o in ipairs(f.standing) do
            if not o.flying and not stands_off(o) and o.along<depth+C.lane then
                local side=lateral(f,o)
                lo,hi=math.min(lo,side),math.max(hi,side)
            end
        end
        local function point(side,d)
            return {x=f.cx+f.az*side+f.ax*d,z=f.cz-f.ax*side+f.az*d}
        end
        local best,limit=nil,math.min(r.s.speed*62,general_dist(r,e)+245)
        for _,side in ipairs({lo-C.wing_margin,hi+C.wing_margin}) do
            local path={point(side,math.max(r.along,f.enemy_front-C.lane)),
                point(side,e.along+25),point((side+finish)*.5,depth)}
            local cost=general_dist(r,path[1])+general_dist(path[1],path[2])
                +general_dist(path[2],path[3])+general_dist(path[3],e)
            if cost<limit then
                local from,clear=r,true
                for _,p in ipairs(path) do
                    if not lane_open(from,p,f.standing) or not r.u:can_reach_position(ground(p.x,p.z)) then
                        clear=false;break
                    end
                    p.s=r.s
                    from=p
                end
                if clear and lane_open(from,e,f.standing) then best,limit=path,cost end
            end
        end
        return best
    end

    -- An alarm anywhere used to recall even a healthy wing already behind
    -- the enemy line. Only finish the last clear leg to a working battery.
    local function final_approach(r,e,job,f)
        if not e.s.arty or r.strength<.5 or exhausted(r) or job.step<#job.path
            or not job.progress or now()-job.progress>=C.stall_limit then return false end
        local d=general_dist(r,e)
        return d<145 and (r.nearest_dist>35 or r.nearest==e)
            and lane_open(r,e,f.standing,d<90 and 35 or C.lane)
    end
    local function press_guns(f,ready)
        if phase=='hold' or f.foes.shooters==0 or f.fire_edge or f.gap>215
            or (f.ours.artillery>0 and f.ours.reach>=f.foes.reach and not f.outgunned)
            or (f.emergency and not f.protected) then return end
        if not (f.cross_range or (f.under_fire>0 and f.fights>0 and f.foes.reach>=200)) then return end
        local occupied,horse,fly={},false,false
        for _,r in ipairs(ready) do
            local j=jobs[r.id]
            if j and j.kind=='raid' then
                occupied[j.target]=true
                if r.s.single then fly=true else horse=true end
            end
        end
        -- One mounted detachment; a non-commanding flying monster can
        -- also land locally once the line is close. Never dive from spawn.
        local choices={}
        for _,r in ipairs(ready) do
            local s=r.s
            local monster=s.single and s.large and s.fly and not (s.lord or s.mage or s.no_melee or s.shooter)
            if not jobs[r.id] and not r.duty and not r.wavering and not exhausted(r)
                and now()>=(raid_retry[r.id] or 0)
                and ((not horse and raider(r) and not r.fighting)
                    or (not fly and monster and r.strength>=.5 and (f.fights>0 or r.nearest_dist<100))) then
                for _,e in ipairs(f.standing) do
                    if not (e.fighting or e.flying or occupied[e.id]) and live_gun(e)
                        and can_melee(r,e) and (e.s.arty or e.s.reach>=180) then
                        local d=general_dist(r,e)
                        if d<(monster and (r.fighting and 44 or 138) or f.cross_range and 290 or 145)
                            and (not r.fighting or (e.s.arty and not r.wavering)) then
                            local v=raid_worth(e)/(1+d/120)
                            choices[#choices+1]={r=r,e=e,value=v,monster=monster}
                        end
                    end
                end
            end
        end
        table.sort(choices,function(a,b)
            if a.value~=b.value then return a.value>b.value end
            if a.r.id~=b.r.id then return a.r.id<b.r.id end
            return a.e.id<b.e.id
        end)
        for _,p in ipairs(choices) do
            local r,e=p.r,p.e
            if not occupied[e.id] and ((p.monster and not fly) or (not p.monster and not horse)) then
                local path=raid_route(r,e,f)
                if not path and f.cross_range and not r.fighting and r.nearest_dist>60 then
                    path=rear_route(r,e,f)
                end
                if path then
                    jobs[r.id]={kind='raid',press=true,target=e.id,path=path,step=1,since=now(),started=now()}
                    assigned[r.id],occupied[e.id]=nil,true
                    if p.monster then fly=true else horse=true end
                    ctx.jot('press','unit',r.id,'target',e.id,'around',#path>0 or nil)
                end
            end
        end
    end
    local function sweep(f,free)
        if (f.counter and f.compact) or (phase=='advance' and f.gap>C.wary_gap) then return end
        local occupied,options,total,count={},{},0,0
        for _,job in pairs(jobs) do
            if job.kind=='raid' then occupied[job.target],count=true,count+1 end
        end
        for _,r in ipairs(f.managed) do if raider(r) then total=total+1 end end
        local limit=math.max(1,math.floor(total*C.raid_share+.5))
        -- Avoid detaching the only mobile screen once the main lines meet.
        if count>=limit or (#f.managed>=6 and (not f.enemy_artillery or f.fights>0)) then return end
        for _,r in ipairs(free) do
            if raider(r) and now()>=(raid_retry[r.id] or 0) and not (reserves and reserves[r.id]) and r.group.mode~='volley'
                and r.group.mode~='intercept' and not f.emergency then
                for _,e in ipairs(f.standing) do
                    if not (e.fighting or e.flying or occupied[e.id]) and can_melee(r,e)
                        and (e.s.arty or e.s.soft or (e.s.shooter and not e.s.mobile_shooter))
                        and (phase~='hold' or e.s.arty or (f.under_fire>0 and e.aiming))
                        and not (r.s.fly and not e.s.arty and f.gap>C.wary_gap and f.their_shots>C.wary_shots) then
                        local score=raid_worth(e)*(e.group.key==f.pressure and 1.15 or 1)
                            /(1+general_dist(r,e)/math.max(1,r.s.speed*16))
                        options[#options+1]={r=r,e=e,value=score}
                    end
                end
            end
        end
        table.sort(options,function(a,b)
            if a.value~=b.value then return a.value>b.value end
            if a.r.id~=b.r.id then return a.r.id<b.r.id end
            return a.e.id<b.e.id
        end)
        for _,p in ipairs(options) do
            if count>=limit then break end
            local r,e=p.r,p.e
            if not jobs[r.id] and not occupied[e.id] then
                local path=raid_route(r,e,f)
                if path then
                    jobs[r.id]={kind='raid',target=e.id,path=path,step=1,since=now(),started=now()}
                    occupied[e.id],count=true,count+1
                    ctx.jot('raid','unit',r.id,'key',r.s.key,'target',e.id,'around',#path>0 or nil)
                end
            end
        end
    end


    -- Eligibility precedes valuation. Keep tactical exceptions (a threatened
    -- flank, an arriving interception) out of the general manoeuvre auction.
    local function eligible(r,e,f,d)
        local s,role=r.s,r.role
        if not can_melee(r,e) or d>600 or s.fixed or s.arty then return false end
        local rescue=e.threatens_support or e.flanking
        if r.stand and d>f.release_range and not rescue then return false end
        -- With a very thin front, a long pursuit can leave the whole wing exposed.
        if f.focus_close and d>130 and r.nearest_dist<105 and not e.fighting and not rescue then return false end
        if r.covering and d>math.max(85,f.intercept) and not rescue then return false end
        if phase=='hold' and d>C.engage and not rescue then return false end
        if r.group.mode=='volley' and d>f.intercept and not rescue then return false end
        if not rescue and r.nearest_dist<260 and d>r.nearest_dist*1.65+55 and role=='line'
            and catchable(r,r.nearest) then return false end
        if #f.managed>=5 and phase=='battle' and d<125 and (e.fighting or e.s.shooter or e.isolated)
            and role~='caster' and role~='shooter' and not (s.large and e.s.spear and not e.fighting)
            and (not s.lord or (r.strength>.45 and (e.held or combat_edge(r,e)>=C.leader_edge))) then
            return true
        end
        if role=='cavalry' then
            local supported=f.line_fights>0 or f.mobile_force or (#f.managed>=6 and e.near<80)
            if rescue or (phase=='battle' and d<115 and (e.fighting or (not e.s.spear and supported))) then return true end
            if e.s.spear and not e.fighting and #f.standing>1 and not f.only_spears then return false end
            if phase=='battle' and #f.managed>=5 and d<=180 and e.fighting then return true end
            if f.mobile_force and phase=='battle' and e.isolated and not e.s.spear and d<=120 then return true end
            if stands_off(e) and not e.fighting and not lane_open(r,e,f.standing) then return false end
            if f.vanguard==e and d<125 and not e.s.spear then return true end
            if phase=='advance' then
                return (f.gap<=C.march_run_gap and timed(r,e,f)) or (f.gap<=C.wary_gap and stands_off(e))
            end
            return f.free_charge or timed(r,e,f) or e.s.arty or (e.s.shooter and e.near>40)
                or (not e.s.spear and d<=C.charge)
        end
        if phase~='battle' and d>C.engage and not rescue and f.vanguard~=e then return false end
        if role=='caster' then
            if f.short_line and s.reach_spell and d>C.engage then return false end
            if f.short_line and ready_for_contact(r) and d<115 and (e.fighting or d<55)
                and (not s.large or not e.s.spear or e.fighting) then return true end
            if r.strength>.5 and phase=='battle' and d<155 and (e.fighting or e.near<40)
                and (s.melee or (s.large and not s.reach_spell)) and combat_edge(r,e)>.5 then return true end
            return s.melee and phase=='battle' and r.strength>.6 and d<=C.engage
                and combat_edge(r,e)>=C.caster_edge and line_target(r,e,f)
        end
        if role=='hero' then
            if f.gap>C.wary_gap and f.line_fights==0 and not (rescue or e.fighting) then return false end
            local edge=combat_edge(r,e)
            if r.strength>.45 and phase=='battle' and
                (not r.s.lord or edge>=C.leader_edge or (e.held and d<80)) then
                -- A lord may help pin a stronger enemy already engaged nearby.
                if (e.fighting or rescue or (stands_off(e) and lane_open(r,e,f.standing)))
                    and d<180 then return true end
            end
            if f.ours.melee==1 and f.ours.shooters==0 and d<=C.engage and not r.wavering and edge>=.6 then return true end
            return (line_target(r,e,f) or f.no_line) and edge>=C.leader_edge
        end
        if role=='shooter' and r.u:ammo_left()~=0 then return s.hybrid and d<35 end
        return catchable(r,e) or (stands_off(e) and (not e.s.mobile_shooter or d<=125))
            or (d<100 and e==r.nearest and not e.s.mobile_shooter and (f.ours.shooters>0 or f.no_line or s.has_ammo))
    end

    local function evaluate(r,e,f,d)
        local horse,hero=r.role=='cavalry',r.role=='hero'
        local fast=horse or hero
        local tier=intercept(e) and 1 or 3
        if e.wavering or ((e.s.lord or e.s.high or e.s.flanker) and e.strength<=.45) then tier=1 end
        local lateral_gap=math.abs((e.x-r.x)*f.az-(e.z-r.z)*f.ax)
        local eta=(d+lateral_gap*(fast and .7 or 1.35))/math.max(1,r.s.speed)
        local score=(combat_edge(r,e)^.68)*(e.worth^.25)/(1+eta/10)
        if e.s.spear and r.s.large and not r.s.single then score=score*(e.fighting and .8 or .25) end
        if e.fighting then score=score*(1.2+rear_of(r,e)*(horse and 1.55 or .85)) end
        if e.s.lord or (e.s.high and e.s.single) then score=score*(fast and 2.1 or 1.25) end
        if e.s.arty or (e.s.shooter and e.aiming) then score=score*(fast and 1.6 or 1.25) end
        if horse then
            if e.s.arty or (e.s.shooter and not e.fighting) then score=score*2.6 end
            if e.s.flanker or e.s.soft then score=score*1.5 end
        elseif hero then
            if e.fighting then score=score*1.6 elseif f.line_fights==0 then score=score*.45 end
        elseif not line_target(r,e,f) then score=score*.23 end
        if e.group.key==f.pressure then score=score*(fast and 1.35 or 1.08) end
        if horse and r.group.mode=='turn' and e.fighting then score=score*1.25 end
        if e.wavering then score=score*2 end
        score=score*(1+.55*(1-e.strength))*(e.strength<=.35 and 2.7 or e.strength<=.55 and 1.4 or 1)
        if (f.fire[e.id] or 0)>0 then score=score*1.3 end
        if e.held and (e.held>=2 or #f.managed<4) and not (intercept(e) or hero or e.s.lord or e.s.arty) then score=score*.35 end
        if e.threatens_support and d<85 then score=score*2 end
        if e.isolated and d<150 then score=score*1.6 end
        if d<=C.chase_reach and stands_off(e) then score=score*2 end
        if f.vanguard==e and d<160 then score=score*4 end
        if r.nearest==e and d<(f.focus_close and 90 or 75) then score=score*(f.focus_close and 3 or 1.65) end
        if e.held and e.held<=2 and d<105 then score=score*4 end
        if d<35 or (d<55 and #f.managed>=5) then tier=1 end
        if d<120 and e.held and e.held<3 then tier=1 end
        if d<90 and not e.fighting then score=score*2 end
        if f.counterattack then
            if d<90 and e.held and e.held<=2 then score=score*2 end
            if d<110 and e.isolated then tier=1;score=score*2 end
            if d<100 and e.wavering then score=score*3 end
        end
        if d<=95 and e.held and e.held<=2 and (r.nearest_dist>C.engage or e.beating) then score=score*2 end
        if e.s.large and r.s.spear and d<115 then tier=1 end
        if e.s.large and r.s.spear then score=score*(f.big_threat and 2.2 or 1.65) end
        if f.outgunned and fast and stands_off(e) and not e.fighting then score=score*1.6 end
        local mission=assigned[r.id]
        if mission and mission.target==e.id and not mission.hunt then
            score=score*(now()-mission.since<C.mission_hold and 3.6 or 1.65)
            if d<=90 then score=score*3 end
        end
        return score,tier
    end

    -- Assign scarce counters first. Every row contains its own alternatives,
    -- so losing one slot to another formation never discards the runner-up.
    local function allocate(f,free)
        local rows,used,chosen={},{},{}
        for _,job in pairs(jobs) do
            if job.target then used[job.target]=(used[job.target] or 0)+1 end
        end
        for _,r in ipairs(free) do
            if not jobs[r.id] and not (reserves and reserves[r.id]) then
                local row={r=r,top=0,next=0,tier=4}
                for _,e in ipairs(f.enemies) do
                    local d=general_dist(r,e)
                    local value,tier
                    if e.routing then
                        value,tier=hunt_value(r,e,f),2
                    elseif eligible(r,e,f,d) then
                        value,tier=evaluate(r,e,f,d)
                    end
                    if value then
                        local room=(intercept(e) or (e.s.single and e.s.large)) and 2 or 1
                        if e.held and (e.held>=2 or #f.managed<4) and tier==3 and r.role~='hero' then room=0 end
                        if (e.isolated or (#f.managed>=4 and f.infantry>=2)) and not e.routing and not e.held then room=2 end
                        if f.vanguard==e and d<160 and not e.held and e.men>60 then room=3 end
                        row[#row+1]={e=e,value=value,tier=tier,room=room}
                        if tier<row.tier then row.top,row.next,row.tier=0,0,tier end
                        if tier==row.tier then
                            if value>row.top then row.top,row.next=value,row.top
                            elseif value>row.next then row.next=value end
                        end
                    end
                end
                row.regret=row.top-.8*row.next
                rows[#rows+1]=row
            end
        end
        table.sort(rows,function(a,b)
            if a.tier~=b.tier then return a.tier<b.tier end
            if a.regret~=b.regret then return a.regret>b.regret end
            return a.r.id<b.r.id
        end)
        for pass=1,2 do
            for _,row in ipairs(rows) do
                local r=row.r
                if not chosen[r.id] then
                    local best,value,tier=nil,0,4
                    for _,p in ipairs(row) do
                        local e=p.e
                        local n=used[e.id] or 0
                        local cap=e.routing and 1 or (e.held and not intercept(e)) and 2 or p.tier==1 and 4 or
                            ((e.s.single or e.s.arty or e.men<=60 or e.held) and 2 or 3)
                        local mission=assigned[r.id]
                        local keep=f.rush_line and r.role=='line' and r.nearest_dist>85 and mission
                            and mission.target==e.id and now()-mission.since<C.mission_hold
                            and not e.routing and not r.u:is_idle()
                        if n<((pass==1 and not keep) and p.room or cap) then
                            -- A second attacker can finish a pinned opponent. A third is usually better elsewhere.
                            local pair=n==1 and not e.routing
                            local v=p.value*(pair and (f.focus_close and 4 or 2.6) or 1)
                            if keep then v=v*4 end
                            if f.focus_close then v=v/(1+n*.13) end
                            if p.tier<tier or (p.tier==tier and v>value) then
                                best,value,tier=e,v,p.tier
                            end
                        end
                    end
                    if best then
                        local old=assigned[r.id]
                        local key=(best.routing and 'hunt:' or 'strike:')..best.id
                        assigned[r.id]={target=best.id,hunt=best.routing,key=key,
                            since=(old and old.key==key) and old.since or now()}
                        used[best.id]=(used[best.id] or 0)+1
                        chosen[r.id]=best
                    end
                end
            end
        end
        return chosen
    end

    local function strike(rec,e,field)
        if e.routing or intercept(e) then
            local plan=melee_order(rec,e,true)
            plan.urgent=e.threatens_support or e.flanking
            return plan
        end
        if rec.role=='cavalry' and e.fighting and not (e.s.single or e.s.shooter or e.s.arty) then
            field.outflank=true
            -- A short relief charge should arrive before the unit it supports breaks.
            local wide = #field.managed<5 or (field.mobile_force and general_dist(rec,e)>120)
            local path = wide and flank_path(rec, e, field)
            if path then
                jobs[rec.id] = {kind='flank', target=e.id, path=path, step=1, since=now(), started=now()}
                local plan = move(path[1].x, path[1].z, true)
                plan.target = e.id
                return plan
            end
        end
        local distance = general_dist(rec, e)
        if rec.role == 'cavalry' then return melee_order(rec, e, distance <= C.melee_run_range) end
        local tired = exhausted(rec)
        -- Once the lines are in, foot runs in from farther so the fight does not stall
        -- under their bows (21:27 still behind on power at 265s).
        local rush = phase == 'battle' and not tired and distance <= C.melee_run_range * 1.15
            and (rec.shot_at or e.fighting or field.under_fire > 0 or e.wavering)
        -- Close straight ahead quickly. Save stamina on a long lateral transfer.
        local closing = field.outgunned or e.along-rec.along >= distance*.45
        local run = (closing and not tired and (distance<=235
                or (field.rush_line and rec.role=='line' and distance<=360 and e.along>rec.along)))
            or distance <= C.charge or lagging(rec, field)
            or (not tired and distance <= C.melee_run_range and (phase == 'battle' or rec.shot_at or e.fighting))
            or rush
        local plan = melee_order(rec, e, run)
        -- Walking is worth a fresh order only for the exhausted; anyone else keeps running.
        plan.spent = tired and not run or nil
        return plan
    end

    -- The engine accepted the melee order, but both position and range
    -- have stopped improving. Try a reachable side step, then re-evaluate.
    -- Never interrupt a volley, a brace or an actual melee to do this.
    local function unstick(r,f)
        local old,t=plans[r.id],now()
        local e=old and old.kind=='attack' and not old.ranged and f.by_id[old.target]
        local full=f.full_line
        if full and not e and old and old.kind=='move' and not old.regroup and phase=='battle'
            and r.nearest and r.nearest_dist<130 and not (r.s.shooter or r.s.soft)
            and (old.x-r.x)*(r.nearest.x-r.x)+(old.z-r.z)*(r.nearest.z-r.z)>0 then
            e=r.nearest
        end
        if not e or e.routing or r.s.fixed or r.flying or r.nearest_dist<(full and 22 or 35)
            or (full and (r.s.arty or r.fighting or r.wavering))
            or (not full and (f.emergency or phase~='battle' or intercept(e)))
            or (r.s.shooter and r.u:ammo_left()~=0 and not (full and old.ranged==false)) then
            progress[r.id]=nil
            return
        end
        local d=general_dist(r,e)
        -- Repeatedly swapping two targets behind the same obstruction
        -- does not count as progress toward the fighting line.
        local crowded=full and r.nearest_dist<130
        local gap=crowded and r.nearest_dist or d
        local p=progress[r.id]
        if not p or (p.target~=e.id and not crowded) or general_dist(p,r)>(full and 20 or 8)
            or gap<p.range-(full and 7 or 8) then
            progress[r.id]={x=r.x,z=r.z,target=e.id,range=gap,since=t}
            return
        end
        if t-p.since<(f.clear_path and 6000 or full and 12000 or C.stall_limit) or (full and not crowded and e.pace>3.5) then return end
        p.since=t
        local dx,dz=(e.x-r.x)/d,(e.z-r.z)/d
        local side=lateral(f,r)<0 and -1 or 1
        if crowded then side=(r.x-f.cx)*dz-(r.z-f.cz)*dx<0 and -1 or 1 end
        for i=1,2 do
            local step,back=55,full and 15 or 0
            if f.clear_path then step,back=60,10 end
            local x,z=r.x+side*dz*step-dx*back,r.z-side*dx*step-dz*back
            if r.u:can_reach_position(ground(x,z)) then
                progress[r.id]=nil
                jobs[r.id]={kind='detour',target=e.id,x=x,z=z,started=t}
                return move(x,z,true)
            end
            side=-side
        end
    end

    -- Never pull a healthy missile monster off a favourable contact to
    -- run away with a full magazine. A lone caster may finish a weakened
    -- target after trying to disengage, while a support caster stays back.
    local function close_defence(r,f)
        local e,s=r.nearest,r.s
        if not e or phase~='battle' or r.fighting or r.wavering or r.strength<.4
            or s.no_melee or s.fixed or not can_melee(r,e) then return end
        -- Close the gap to the nearest threat. Keep ranged casters,
        -- depleted supports and large units facing fresh spears out.
        if f.short_line and ready_for_contact(r) and r.nearest_dist<120
            and (e.fighting or r.nearest_dist<45)
            and (not s.large or not e.s.spear or e.fighting) then
            return melee_order(r,e,true)
        end
        if r.role=='shooter' and s.large and s.single and r.nearest_dist<32
            and s.damage+s.ap_damage>=180 and combat_edge(r,e)>=1.1 then
            return melee_order(r,e,true)
        end
        if r.role~='caster' then return end
        if f.ours.foot==0 and f.ours.melee<=1 and f.ours.shooters==0 then
            exposed[r.id]=exposed[r.id] or now()
            if now()-exposed[r.id]>=15000 and r.nearest_dist<65 and not s.reach_spell and #f.standing==1
                and (e.wavering or combat_edge(r,e)>=1.2) then
                return melee_order(r,e,true)
            end
        else exposed[r.id]=nil end
    end

    -- When two enemies already hold a unit in place, choose the one
    -- whose damage we can remove fastest. A free neighbour can help
    -- if the detour is short. Only a combat-capable single entity on
    -- the pivot may give up an active ranged role for this job.
    local function support_melee(r,f)
        local s=r.s
        if not f.short_line or s.arty or s.fixed or s.no_melee then return end
        local narrow=f.pivot
        local tied=r.fighting
        if s.soft and not (narrow and ready_for_contact(r)) then return end
        if not tied then
            if r.wavering or r.flying or r.nearest_dist>=(narrow and 188 or 135) then return end
            if s.mage and not ready_for_contact(r) then return end
            if s.shooter and not (narrow and s.single and ready_for_contact(r)
                and s.damage+s.ap_damage>=210) then return end
        end
        local best,score,count=nil,0,0
        local old=plans[r.id]
        local keep=(f.under_fire>0 or f.enemy_artillery) and old and old.previous
            and old.kind=='attack' and not old.ranged
            and now()-old.since<C.melee_hold and not r.u:is_idle() and old.target
        for _,e in ipairs(f.standing) do
            if e.fighting and e.held and can_melee(r,e) then
                local d=general_dist(r,e)
                if d<(tied and 13 or r.nearest_dist+(narrow and 20 or 42)) then
                    count=count+1
                    local danger=blows(e,r)
                    local v=blows(r,e)*danger/toughness(e)
                    -- If the line has reserves, do not feed extra infantry
                    -- into a monster that can rout them before help arrives.
                    if not tied and f.lanes and f.wall and f.our_power>1.5*f.their_power
                        and not s.large and e.s.single and e.s.large and danger*18>toughness(r) then
                        v=v*.3
                    end
                    if e.wavering then v=v*(tied and 2 or 1.6) end
                    if not tied then v=v/(narrow and (d+12)^2.1 or d+18) end
                    if v>score then best,score=e,v end
                end
            end
        end
        if best and (not tied or count>1) then
            local target=keep and f.by_id[keep]
            -- Interrupt A -> B -> A oscillation without suppressing the
            -- first switch, a rescue or the chance to break a wavering foe.
            if target and best.id==old.previous and not target.routing and can_melee(r,target)
                and not (best.threatens_support or best.wavering or best.flanking)
                and general_dist(r,target)<math.min(105,r.nearest_dist+25)
                and (not tied or general_dist(r,target)<14) then return KEEP end
            return melee_order(r,best,not tied)
        end
    end

    -- A spent enemy line can leave a faster battery as the last
    -- standing target. Waiting for a favourable intercept never works
    -- while that battery is stationary and shooting.
    local function finish(r,f)
        if not f.finish or r.fighting or r.s.no_melee or r.s.fixed or r.s.arty
            or r.s.shooter or r.wavering or r.flying then return end
        if r.s.soft and (r.s.reach_spell or f.ours.melee>0) then return end
        local best,d=nil,FAR
        for _,e in ipairs(f.standing) do
            if can_melee(r,e) and (not e.s.large or not r.s.soft or e.wavering or e.s.shooter) then
                local range=general_dist(r,e)
                if range<d then best,d=e,range end
            end
        end
        if best and d<680 then return melee_order(r,best,true) end
    end
    local function reflex(rec, field)
        if phase == 'pursuit' then return end
        if needs_rest(rec) then
            jobs[rec.id] = nil
            return plan_rest(rec, field)
        end
        local step = run_job(rec, field)
        if step then return step end
        if field.full_line then
            local reroute=unstick(rec,field)
            if reroute then return reroute end
        end
        if rec.fighting then
            if reserves then reserves[rec.id] = nil end
            return support_melee(rec,field) or plan_rotate(rec, field) or plan_breakoff(rec, field) or plan_cover(rec, field)
                or stop_following(rec) or KEEP
        end
        local stand = plan_brace(rec, field)
        if stand then return stand end
        local contact=support_melee(rec,field) or close_defence(rec,field) or finish(rec,field)
        if contact then return contact end
        if field.pivot and rec.role=='cavalry' and not (rec.s.no_melee or rec.s.soft or rec.wavering) and rec.strength>.5 then
            local best,score=nil,0
            for _,e in ipairs(field.standing) do
                if (e.s.shooter or e.s.arty) and not e.fighting and can_melee(rec,e) and lane_open(rec,e,field.standing) then
                    local d=general_dist(rec,e)
                    if d<220 and d<rec.nearest_dist+95 then
                        local v=e.worth/(1+d/70)
                        if v>score then best,score=e,v end
                    end
                end
            end
            if best then return melee_order(rec,best,true) end
        end
        if rec.role == 'caster' then return plan_cover(rec, field) end
        if not field.full_line then return unstick(rec,field) end
    end

    -- Pursuit: everything that can catch the routed goes after them, shooters shoot them.
    local function plan_chase(rec, field, load)
        local s = rec.s
        local old = plans[rec.id]
        if s.arty or rec.fighting then return end
        ctx.hold_fire(rec, false)
        if old and old.target and field.by_id[old.target] and not rec.u:is_idle() then return end
        if s.has_ammo and rec.u:ammo_left() ~= 0 then
            for _, e in ipairs(field.enemies) do
                if clear_shot(rec, e, field) then return attack(e, false, true) end
            end
        end
        if s.no_melee then return end
        local best, best_score = nil, 0
        for _, e in ipairs(field.enemies) do
            if can_melee(rec, e) then
                local distance = general_dist(rec, e)
                if s.speed >= e.s.speed * 1.05 or distance < 30 then
                    -- The shattered are gone anyway, those who can still rally are not.
                    local score = (100 + e.worth) * (e.shattered and .6 or 1) / (1 + (load[e.id] or 0)) / (1 + distance / 60)
                    if score > best_score then best, best_score = e, score end
                end
            end
        end
        if best then
            load[best.id] = (load[best.id] or 0) + 1
            return melee_order(rec, best, true)
        end
    end

    local function rank(rec)
        local role = rec.role
        return role == 'arty' and 1 or role == 'shooter' and 2 or role == 'cavalry' and 3 or 4
    end
    -- The right pivot can uncover the opposite side of a central battery.
    -- Keep one free spear on that side, level with the infantry rank.
    local function guard_open_wing(f,free)
        if not f.compact or not f.counter or f.infantry<4 or f.our_shots<=0 then return end
        local cover,wing
        for _,r in ipairs(f.friends) do
            if r.role=='shooter' and not r.routing and not r.flying and r.u:ammo_left()~=0 then
                f.screen_ranged=true
                local w=lateral(f,r)
                if w<0 and w>-C.sector_width/2 and (not wing or w<wing) then
                    cover,wing=r,w
                end
            end
        end
        if not cover then return end
        local best,distance=nil,180
        for _,r in ipairs(free) do
            if r.stand and r.role=='line' and r.s.spear and lateral(f,r)<0 then
                local d=general_dist(cover,r)
                if d<distance then best,distance=r,d end
            end
        end
        if best then best.guard_wing=wing end
    end

    local function fallback(r,f)
        if r.role=='caster' then
            local e,s=r.nearest,r.s
            if phase=='battle' and f.fights>0 and e and not s.reach_spell and r.nearest_dist<95
                and can_melee(r,e) and r.strength>.5 and (s.melee or s.damage+s.ap_damage>200)
                and (e.fighting or combat_edge(r,e)>=1) then return melee_order(r,e,true) end
            if phase~='hold' then
                return back_away(r,f) or close_in(r,f,(r.s.reach_spell or 130)*.85,C.caster_setback)
                    or (phase=='advance' and plan_march(r,f))
            end
            return stop_running(r)
        end
        if reserves and reserves[r.id] then return plan_reserve(r,f) end
        if r.role=='cavalry' and phase=='battle' and #f.managed>=5 and not r.stand and r.nearest and r.nearest_dist>75 and not r.s.fixed then
            local ally,range=nil,245
            for _,a in ipairs(f.managed) do
                if a.fighting and general_dist(a,r)<range then ally,range=a,general_dist(a,r) end
            end
            if ally and range>45 then
                local x,z=ally.x-f.ax*20,ally.z-f.az*20
                if r.u:can_reach_position(ground(x,z)) then return move(x,z,true) end
            end
        end
        -- Hold a spear screen in front of a missile-heavy army against mobile wings.
        if r.stand and f.ours.shooters>=3 and r.s.spear and f.foes.fast>=2 and not f.enemy_artillery then
            local best,dist=nil,160
            for _,u in ipairs(f.managed) do
                if not u.routing and (u.s.arty or u.s.shooter) and not u.s.single then
                    local k=general_dist(r,u)
                    if k<dist then best,dist=u,k end
                end
            end
            if best then
                local guard=math.max(32,r.along-best.along)
                local x,z=best.x+guard*f.ax,best.z+guard*f.az
                if (r.x-x)^2+(r.z-z)^2>25^2 and r.u:can_reach_position(ground(x,z)) then return move(x,z,true) end
                return stop_running(r)
            end
        end
        if r.stand and not f.enemy_artillery then
            -- Draw the wings together while the enemy advances. Leave the
            -- formation spread when hostile artillery is still active.
            local offset=lateral(f,r)-(r.guard_wing or (f.compact and (f.wall and 15 or 40) or 0))
            if math.abs(offset)>(f.compact and 22 or 45) then
                local shift=offset*(f.wall and .55 or f.compact and .82 or .64)
                local step=0
                -- With enough foot to cover both wings, put the other
                -- spear formations in front of the ranged line.
                if not r.guard_wing and f.screen_ranged and r.s.spear then
                    step=math.min(20,math.max(0,f.line_anchor+55-r.along))
                end
                local x,z=r.x-shift*f.az+step*f.ax,r.z+shift*f.ax+step*f.az
                if r.u:can_reach_position(ground(x,z)) then return move(x,z,true) end
            end
        end
        if r.covering or r.stand or phase=='hold' or r.group.mode=='volley' then return stop_running(r) end
        if phase=='advance' or (r.role~='cavalry' and lagging(r,f)) then return plan_march(r,f) end
        if r.role=='cavalry' then return stop_running(r) end
        if r.role=='hero' then return near_the_fight(r,f) end
        -- Close on the edge of a saturated fight. Keep the unit available
        -- without adding a fourth attack order to the same tiny target.
        if r.role=='line' and r.nearest and r.nearest_dist>75 and not r.s.fixed
            and r.group.mode~='guard' and catchable(r,r.nearest) then
            local k=1-45/r.nearest_dist
            local x,z=r.x+(r.nearest.x-r.x)*k,r.z+(r.nearest.z-r.z)*k
            if r.u:can_reach_position(ground(x,z)) then return move(x,z,true) end
        end
    end

    local function submit(f,queue,r,plan)
        local old=plans[r.id]
        -- A slot expires with the assembly. Retry until the new order
        -- is actually issued, even if this tick runs out of orders.
        if old and old.regroup and not f.regroup and not r.fighting
            and (not plan or plan==KEEP) then plan={kind='halt',urgent=true} end
        if not plan or plan==KEEP then return end
        local priority=plan.urgent and 1 or plan.ranged and 2 or plan.kind=='attack' and 3 or 4
        queue[#queue+1]={rec=r,plan=plan,priority=priority,last=old and old.at or -1}
    end
    local function dispatch(f,queue)
        table.sort(queue,function(a,b)
            if a.priority~=b.priority then return a.priority<b.priority end
            if a.last~=b.last then return a.last<b.last end
            return a.rec.id<b.rec.id
        end)
        for _,p in ipairs(queue) do
            if f.orders>=f.order_limit then break end
            ctx.order(p.rec,p.plan,f)
        end
    end

    -- Choose the opening once, before contact. Keep mutual support
    -- without sending units back through their own deployment.
    local function opening_shape(f,ready)
        if not f.form_line then return end
        local a,b=f.ours,f.foes
        local similar=math.abs(a.fast-b.fast)<=1 and math.abs(a.shooters-b.shooters)<=1
            and math.abs(a.large/f.our_power-b.large/f.their_power)<.15
        S.lanes=not similar or #f.friends>#f.standing or math.abs(a.nominal-b.nominal)>80
        -- With a numerical reserve, put the direct shooters outside
        -- the screen. Keep an established extra-range volley in place.
        if S.lanes and not f.range_edge and a.shooters*2>=#ready then
            if #f.friends>#f.standing then return 'crossfire' end
            S.heavy_guns=true
            return 'pivot'
        end
        if #f.friends>#f.standing and f.our_power>1.45*f.their_power then return 'compact' end
        if not similar then return 'pivot' end
        local ranged,volley,long,platforms=0,0,0,0
        local ranges,split={},false
        for _,r in ipairs(ready) do
            local s=r.s
            if s.has_ammo and r.u:ammo_left()~=0 then
                ranged=ranged+1
                local reach=role_range(s)
                if reach>=200 and s.large then platforms=platforms+1 end
                if reach>=310 then long=long+1 end
                ranges[reach]=(ranges[reach] or 0)+1
                volley=math.max(volley,ranges[reach])
                if s.direct or s.arty or reach<100 or reach<a.nominal-40 then split=true end
            end
        end
        if ranged*2>#ready and a.artillery==0 and a.nominal<300 then return 'compact' end
        S.heavy_guns=ranged*2>=#ready and platforms>=2
        if S.heavy_guns and a.artillery<=1 then return 'barrage' end
        if not split or ranged*3<#ready then return 'compact' end
        -- A group with a common range can turn and then open together.
        -- Give dissimilar platforms individual lanes.
        if volley>=3 or long>=2 then return 'pivot' end
        return 'crossfire'
    end
    local function in_opening_range(r)
        return (r.s.shooter or r.s.arty) and r.nearest and r.u:ammo_left()~=0
            and (r.long_shot or (r.nearest_dist<=r.s.reach and r.u:unit_in_range(r.nearest.u)))
    end
    local function rally_slots(f,ready,front,shift,short,shape)
        local pitch=shape and 18 or 16
        local columns,spacing,interval=short and 3 or 4,short and pitch or 29,short and pitch or 28
        local rows={{},{}}
        for _,r in ipairs(ready) do
            if not r.s.fixed and (shape or not r.s.arty) then
                local back=r.role=='caster' or r.role=='shooter'
                if shape then back=r.s.arty or (back and not ready_for_contact(r)) end
                if shape=='barrage' and r.s.single and r.s.large and not (r.s.arty or r.s.reach_spell)
                    and fire_pressure(r)<40 then back=false end
                local row=rows[back and 2 or 1]
                row[#row+1]=r
            end
        end
        local slots,front_ranks={},1
        local rear_spacing=shape=='compact' and f.ours.shooters*2>#ready and 30 or shape and 18 or short and 32 or 0
        for k,row in ipairs(rows) do
            table.sort(row,function(a,b)
                local x,y=lateral(f,a),lateral(f,b)
                return x<y or (x==y and a.id<b.id)
            end)
            local ranks=math.max(1,math.ceil(#row/columns))
            -- A rank that would need to back up must spread across the
            -- line instead of stacking several files at the same spot.
            if #row>0 then
                local leading=-FAR
                for _,r in ipairs(row) do leading=math.max(leading,r.along) end
                local room=front-leading+(k==1 and 5 or -front_ranks*interval-rear_spacing)
                if k==1 then
                    -- Keep depth already present in the deployment. Reserve
                    -- a full interval only where the support line needs it.
                    local rear=-FAR
                    for _,r in ipairs(rows[2]) do rear=math.max(rear,r.along) end
                    room=math.min(room+interval*.5,front+5-rear-interval)
                end
                ranks=math.min(ranks,math.max(1,1+math.floor(room/interval)))
            end
            local width=math.ceil(#row/ranks)
            if k==1 then front_ranks=ranks end
            for i,r in ipairs(row) do
                local rank=(i-1)%ranks
                local lateral_step=(math.floor((i-1)/ranks)-(width-1)/2+rank*.25)*spacing
                -- Keep the rear rank outside the first collision even
                -- when there are very few line units to soak it up.
                local rear_gap=rear_spacing
                if shape=='crossfire' and k==2 then
                    if r.s.arty then rear_gap=92
                    elseif r.s.direct then
                        rear_gap=32
                        lateral_step=lateral_step+(lateral_step<0 and -38 or 38)
                    elseif r.s.shooter then rear_gap=60 end
                elseif not shape and short and k==2 and f.ours.shooters*3>=#f.managed then
                    -- Give direct shooters a lane outside the shield line.
                    -- Arcing fire can stay behind the centre.
                    if r.s.direct then
                        lateral_step=lateral_step+(lateral_step>0 and 32 or -32)
                        -- When deployed level with the bowmen, take the
                        -- outside lane halfway up to the front rank.
                        rear_gap=math.min(22,(front-r.along)/2-front_ranks*interval)
                    else
                        rear_gap=48
                    end
                end
                local back=(k==1 and -5 or front_ranks*interval+rear_gap)+rank*interval
                slots[r.id]={side=lateral_step,back=back}
            end
        end
        -- Clamping forward movement and shortening orders at a boundary
        -- can project different ranks onto the same point. Reserve actual
        -- positions across both rows, including units that stay to fire.
        local anchors,movers={},{}
        for _,r in ipairs(ready) do
            if not slots[r.id] or (r.threat_dist>55 and in_opening_range(r)) then
                anchors[#anchors+1]=r
                if slots[r.id] then slots[r.id].x,slots[r.id].z=r.x,r.z end
            else
                movers[#movers+1]=r
            end
        end
        local gap=math.min(spacing,interval)
        local function free(positions,x,z)
            for _,q in ipairs(positions) do
                if (q.x-x)^2+(q.z-z)^2<gap^2-.001 then return false end
            end
            return true
        end
        for _,scale in ipairs({1,.6,.3}) do
            local clear,used=true,{}
            for _,r in ipairs(anchors) do used[#used+1]=r end
            for _,r in ipairs(movers) do
                local p=slots[r.id]
                local side=(shift+p.side-lateral(f,r))*scale
                local step=math.max(0,front-p.back-r.along)*scale
                local direction=side>0 and 1 or -1
                p.x=nil
                -- Search symmetrically, preferring the unit's own wing.
                for i=0,2*#used do
                    local offset=side+direction*math.ceil(i/2)*gap
                    direction=-direction
                    local x,z=r.x+offset*f.az+step*f.ax,r.z-offset*f.ax+step*f.az
                    if offset^2+step^2<=12^2 then x,z=r.x,r.z end
                    if free(used,x,z) and r.u:can_reach_position(ground(x,z)) then
                        p.x,p.z=x,z
                        used[#used+1]=p
                        break
                    end
                end
                if not p.x then clear=false;break end
            end
            if clear then return slots end
        end
    end

    -- Preserve a working firing position, even for a single boosted bow.
    -- fire_control still verifies line of sight, friendly fire and ammunition.
    local function ready_to_fire(r,p)
        if r.threat_dist>55 and in_opening_range(r) then return true end
        if not S.formation then
            return r.s.arty or (r.role=='shooter' and (r.s.fixed or r.nearest_dist<r.s.reach*.68))
        end
        if r.s.fixed then return true end
        if S.formation=='barrage' and r.s.reach>=180 then return r.nearest_dist<r.s.reach*0.9 end
        if S.formation=='pivot' or S.formation=='barrage' then
            return (r.role=='shooter' or r.s.arty) and r.nearest_dist<r.s.reach
                and (not p or general_dist(r,p)<32 or r.nearest_dist<65)
        end
        if r.s.arty then
            if S.formation=='crossfire' then
                return (not p or general_dist(r,p)<65) and r.nearest_dist<r.s.reach*.96
            end
            return r.nearest_dist<r.s.reach*.89
        end
        return r.role=='shooter' and r.nearest_dist<r.s.reach*.68
    end

    local function regroup(f,ready,queue)
        if S.opening_done then return end
        local t=now()
        local full=S.formation or (not S.rally and f.form_line)
        -- A reinforcement or a newly visible wing may reverse the
        -- assessment. Do not continue the old assembly under the new one.
        if S.rally and (#f.standing>S.rally.enemies or #ready~=S.rally.count
            or (S.formation and f.underdog) or (not S.formation and not f.underdog)) then
            f.interrupted=true
            S.opening_done,S.rally=true,nil
            return
        end
        if ctx.doctrine()~='auto' or phase=='pursuit' or (f.rear_alarm and f.cross_range)
            or f.under_fire>=(full and 3 or 1) or f.fights>0
            or not (f.underdog or f.form_line) or #ready<4 or #ready*2<#f.friends or #f.standing<4 then
            S.opening_done,S.rally=true,nil
            return
        end
        local pressure=0
        for _,e in ipairs(f.standing) do
            pressure=pressure+e.worth*(lateral(f,e)>0 and 1 or -1)
        end
        local short=S.short_line or (not S.rally and (f.form_line or
            (#f.friends*10<=#f.standing*7 and f.our_power<.70*f.their_power)))
        local near=FAR
        for _,r in ipairs(ready) do
            near=math.min(near,r.nearest_dist)
            if r.threat_dist<(full and 22 or short and 30 or 35)
                or r.nearest_dist<(full and 21 or 28) or exhausted(r) then
                S.opening_done,S.rally=true,nil
                return
            end
        end
        if not S.rally then
            if near>420 then return end
            local shape=opening_shape(f,ready)
            -- Skip movement at contact distance, retaining the profile
            -- used by targeting and blocked-lane recovery.
            local close=math.min(near,f.gap)<=f.engage_gap
            -- Do not spend the opening widening a range deficit under
            -- artillery. Keep formation metadata for the actual advance.
            local outranged=phase~='hold' and f.outgunned and f.cross_range and f.ours.foot>=2 and f.ours.fast>=2
                and f.foes.artillery>0 and f.front-f.line_anchor<=40 and near<=f.foes.reach
                and f.ours.artillery==0 and f.formed_support>=2
            if close or outranged then
                S.opening_done,S.rallied,S.short_line,S.formation=true,true,short,shape
                S.thin=f.our_power<.70*f.their_power
                if outranged then ctx.jot('advance','reason','outranged','reach',f.ours.reach,'opposing',f.foes.reach) end
                return
            end
            local firing=0
            for _,r in ipairs(ready) do
                if in_opening_range(r) then firing=firing+1 end
            end
            -- Set the guard in front of a firing line. With no working
            -- volley, close the distance as a group. An outnumbered line
            -- can shorten its frontage without conceding ground.
            local guard=phase=='hold' or (firing>0 and not f.outgunned)
            local advance=guard and 32 or 45
            if f.underdog and not guard then
                -- Keep a thin line close to its support. If both started
                -- abreast, the infantry must create the missing separation.
                advance=short and 26 or 50
                if short then
                    for _,r in ipairs(ready) do
                        if (r.role=='shooter' or r.s.arty) and r.along>=f.front-20 then
                            advance=50
                            break
                        end
                    end
                end
            end
            advance=math.max(0,math.min(advance,f.gap-C.contact))
            local front=math.max(0,math.min(f.front,f.line_anchor+35))+advance
            local offset=f.range_edge and 30 or (short and f.underdog) and 100 or 45
            local shift=(pressure>0 and -1 or 1)*offset
            local slots=rally_slots(f,ready,front,shift,short,shape)
            if not slots then S.opening_done=true;return end
            S.rallied,S.short_line,S.formation=true,short,shape
            S.thin=f.our_power<.70*f.their_power
            S.rally={start=t,slots=slots,ex=f.ex,ez=f.ez,ax=f.ax,az=f.az,
                count=#ready,enemies=#f.standing,power=f.our_power}
            ctx.jot('regroup','ours',f.our_power,'theirs',f.their_power,'advance',advance,'firing',firing,
                'short_line',short or nil,'formation',S.formation)
        end
        local elapsed=t-S.rally.start
        f.formation,f.heavy_guns=S.formation,S.heavy_guns
        local closing=(S.rally.ex-f.ex)*S.rally.ax+(S.rally.ez-f.ez)*S.rally.az
        f.interrupted=(elapsed>=11000 and closing<9)
            or (elapsed>=3500 and closing<2 and f.outgunned and f.under_fire>0 and f.foes.artillery>0)
            or (S.formation and f.our_power<.94*S.rally.power)
        local limit=f.press_edge and 16000 or 55000
        local release=(f.press_edge or f.ours.shooters==0) and f.engage_gap or 60
        if not S.formation then release=75 end
        if near<=release or f.gap<=release or elapsed>=limit or f.interrupted then
            S.opening_done,S.rally=true,nil
            return
        end
        for _,r in ipairs(ready) do
            local p=S.rally.slots[r.id]
            if (p and not r.u:can_reach_position(ground(p.x,p.z)))
                or (not p and not r.s.fixed and (S.formation or not r.s.arty)) then
                f.interrupted=true
                S.opening_done,S.rally=true,nil
                return
            end
        end
        f.regroup=true
        for _,r in ipairs(ready) do
            local p=S.rally.slots[r.id]
            if ready_to_fire(r,p) then
                submit(f,queue,r,fire_control(r,f))
            elseif p and general_dist(r,p)>12 then
                local w=r.u:ordered_width()
                local width=w and w>0 and not r.s.single and math.min(w,short and (S.formation and 18 or 16) or 25) or nil
                local order=move(p.x,p.z,true,general_bearing(S.rally.ax,S.rally.az),width)
                order.regroup=true
                submit(f,queue,r,order)
            end
        end
        return true
    end

    function tactics.command(f)
        for id in pairs(pursued) do
            if not f.by_id[id] or not f.by_id[id].routing then pursued[id]=nil end
        end
        picture(f)
        -- At a short start the enemy is already inside the running
        -- approach. Keep local interceptions instead of staging two guards.
        if S.room_to_screen==nil and #f.standing>0 then
            S.room_to_screen=f.fights==0 and f.gap>C.march_run_gap
        end
        pcall(note_threats,f)
        compare_forces(f)
        intent(f)
        f.orders,f.order_limit,f.fire=0,(phase=='advance' and f.march) and #f.managed or T.orders_per_tick,{}
        f.pace,f.run_pace,f.no_line=99,99,true
        f.only_spears=true
        for _,e in ipairs(f.standing) do
            if e.s.arty and e.u:ammo_left()~=0 then f.enemy_artillery=true end
            if not e.s.spear then f.only_spears=false end
            if e.near<150 and not e.fighting then
                local cover=0
                for _,other in ipairs(f.standing) do
                    if other~=e and not stands_off(other) and general_dist(e,other)<70 then cover=cover+1 end
                end
                e.isolated=cover==0
            end
            if not (stands_off(e) or e.s.single or e.s.flanker) then f.no_line=false end
            if e.threatens_support or e.flanking then f.emergency=true end
        end
        -- Punish an exposed spearhead with a local numerical advantage.
        -- Commit multiple units only when all can arrive before its support.
        if #f.managed>=4 then
            local best=0
            for _,e in ipairs(f.standing) do
                if e.near<145 and not e.flying and not e.s.shooter and not e.s.arty then
                    local available,enemy=0,0
                    for _,r in ipairs(f.managed) do
                        if not r.routing and not stands_off(r) and general_dist(r,e)<135 then
                            available=available+1
                        end
                    end
                    for _,other in ipairs(f.standing) do
                        if general_dist(other,e)<65 then enemy=enemy+1 end
                    end
                    local benefit=available*e.worth/(enemy*(e.near+30))
                    if available>enemy and benefit>best then best,f.vanguard=benefit,e end
                end
            end
        end
        local ready,queue,free,load={},{},{},{}
        for _,r in ipairs(f.managed) do
            if ctx.can_order(r) then
                ctx.adopt(r)
                if r.fighting then
                    fight_since[r.id]=fight_since[r.id] or now()
                    progress[r.id],evasion[r.id]=nil,nil
                else fight_since[r.id]=nil end
                if r.role~='arty' then
                    if r.s.walk>0 then f.pace=math.min(f.pace,r.s.walk) end
                    if r.s.speed>0 then f.run_pace=math.min(f.run_pace,r.s.speed) end
                end
                if (r.s.extended or r.long_shot) and (r.s.shooter or (r.s.arty and r.u:ammo_left()~=0)) then f.range_edge=true end
                if not f.free_fire or r.fighting or not r.s.has_ammo then blocked_shots[r.id]=nil end
                ready[#ready+1]=r
            else
                blocked_shots[r.id]=nil
                jobs[r.id],assigned[r.id],progress[r.id],evasion[r.id],exposed[r.id]=nil,nil,nil,nil,nil
            end
        end
        table.sort(ready,function(a,b)
            if rank(a)~=rank(b) then return rank(a)<rank(b) end
            return a.id<b.id
        end)
        f.form_line=#ready>=6 and #f.standing>=4 and #ready*3>=#f.friends*2
            and f.our_power>=f.their_power*.98 and #f.friends>=#f.standing
        f.formed_support=0
        if ctx.doctrine()=='auto' and f.ours.shooters>0 and f.foes.shooters>=2 and not f.fire_edge then
            local batteries=0
            for _,e in ipairs(f.standing) do
                if live_gun(e) and e.s.reach>=math.max(200,f.ours.reach+40) then batteries=batteries+1 end
            end
            f.cross_range=batteries>=2
            if f.cross_range and not S.opening_done then
                for _,a in ipairs(ready) do
                    if live_gun(a) and not a.s.single then
                        for _,r in ipairs(ready) do
                            if r.role=='line' and r.along>a.along and general_dist(a,r)<=45 then
                                f.formed_support=f.formed_support+1
                                break
                            end
                        end
                    end
                end
            end
        end
        local auto=ctx.doctrine()=='auto'
        f.press_edge=auto and phase~='hold' and #f.standing>0 and f.our_power>f.their_power*C.superior_ratio
        f.engage_gap=f.press_edge and C.superior_gap or C.contact
        local assembling=S.rally~=nil
        if regroup(f,ready,queue) then return dispatch(f,queue) end
        f.formation=auto and S.formation or nil
        f.heavy_guns=f.formation and S.heavy_guns
        f.full_line=f.formation~=nil
        f.lanes=f.full_line and S.lanes
        f.pivot=f.formation=='pivot' or f.formation=='barrage'
        f.cover_fire=f.pivot or f.formation=='crossfire'
        f.counterattack=S.rallied and (f.full_line or f.underdog) and auto
        f.severe=f.counterattack and S.thin
        f.focus_close=f.severe or f.full_line
        f.short_line=f.focus_close and S.short_line
        f.finish=f.full_line and phase=='battle' and (#f.standing<=2 or
            (#f.standing*2<=#ready and f.our_power>f.their_power*1.45))
        -- Faster obstacle recovery needs a decisive lead. Keep the
        -- screen together if the last few enemies still match our power.
        f.clear_path=f.finish and f.our_power>=f.their_power*2
        if assembling and phase=='advance' then
            f.march,march_at,f.order_limit=true,now(),#f.managed
        end
        if phase=='pursuit' then
            progress,evasion,exposed={},{},{}
            for _,r in ipairs(ready) do
                jobs[r.id],assigned[r.id]=nil,nil
                submit(f,queue,r,plan_chase(r,f,load))
            end
            return dispatch(f,queue)
        end
        if auto and #f.managed>=4 and phase~='hold' then
            -- When our foot are crossing open ground under artillery
            -- fire with no ranged support, close together at a run.
            if f.outgunned and f.enemy_artillery and f.ours.shooters==0 and f.ours.foot>=2 then
                f.rush_line=f.under_fire>=2
                -- Support ongoing contacts along the shortest route.
                -- Leave openings to exposed guns to the mounted wing.
                f.focus_close,f.short_line,f.pivot=true,true,true
            end
            screen_backline(f,ready)
            follow_break(f,ready)
            press_guns(f,ready)
        end
        for _,r in ipairs(ready) do
            local job=jobs[r.id]
            if job and job.press then
                local target=f.by_id[job.target]
                local reason
                if not auto then reason='doctrine'
                elseif not target or target.routing or not live_gun(target) or not can_melee(r,target) then reason='target'
                elseif r.wavering or r.strength<.32 then reason='strength'
                elseif f.emergency and not r.fighting and not f.protected
                    and not final_approach(r,target,job,f) then reason='recall' end
                if reason then
                    jobs[r.id]=nil
                    ctx.jot('press_end','unit',r.id,'target',job.target,'reason',reason)
                end
            elseif job and (job.kind=='flank' or job.kind=='raid') and f.emergency and not r.fighting then
                jobs[r.id]=nil
            end
            local plan=r.duty or reflex(r,f)
            if not plan and (r.s.arty or (r.role=='shooter' and r.u:ammo_left()~=0
                and not (r.s.hybrid and r.nearest_dist<35))) then
                plan=fire_control(r,f)
            end
            if plan then submit(f,queue,r,plan) else free[#free+1]=r end
        end
        sectors(f,ready)
        -- Countercharge: if enemy vanguard is already moving to us, keep
        -- mutual support instead of running through their line.
        local t=now()
        f.compact=not f.enemy_artillery
        local press=auto and not f.underdog and phase~='hold'
        f.release_range=press and f.engage_gap or f.compact and 55 or 75
        f.intercept=press and f.release_range or 65
        if S.screen_since and t-S.screen_since>=C.screen_duration then
            S.screen_cooldown,S.screen_since=t+C.screen_rearm,nil
        end
        if #ready>=4 and phase~='hold' and f.fights==0 and f.under_fire==0
            and (not press or (f.stop_shoot and not f.press_edge)) and t>=(S.screen_cooldown or 0) then
            -- Velocity starts at zero on the first sighting. A short
            -- assembly window avoids launching a raid during this gap.
            local forming=f.compact and f.gap>C.contact and not f.stop_shoot and t-phase_at<C.screen_setup
            for _,r in ipairs(free) do
                local e=r.threat
                if e and (forming or (e.vx*(r.x-e.x)+e.vz*(r.z-e.z))>2*r.threat_dist)
                    and r.threat_dist>f.release_range and r.threat_dist<(f.compact and 260 or 230)
                    and (r.role=='line' or r.role=='hero' or r.role=='cavalry') then
                    r.stand=true
                    S.screen_since=S.screen_since or t
                    f.counter=true
                end
            end
        end
        if not f.counter then S.screen_since=nil end
        -- Cover a nearby battery while it actually fires. A volley
        -- on the other wing must not pin an unrelated infantry group.
        if f.fire_edge and f.stop_shoot and f.line_fights==0 and f.under_fire==0 then
            for _,r in ipairs(free) do
                if r.role=='line' and r.group.mode~='intercept' then
                    for _,u in ipairs(ready) do
                        if u.solution and u.group.mode=='volley' and general_dist(r,u)<115 then
                            r.covering=true
                            break
                        end
                    end
                end
            end
        end
        reserves_for(f)
        guard_open_wing(f,free)
        sweep(f,free)
        local chosen=allocate(f,free)
        for _,r in ipairs(free) do
            local e,plan=chosen[r.id]
            if jobs[r.id] then plan=run_job(r,f)
            elseif e then plan=strike(r,e,f)
            else
                local old=assigned[r.id]
                local previous=old and f.by_id[old.target]
                if previous and not previous.routing and now()-old.since<C.mission_hold
                    and eligible(r,previous,f,general_dist(r,previous)) then
                    plan=strike(r,previous,f)
                else
                    assigned[r.id]=nil
                    plan=fallback(r,f)
                end
            end
            submit(f,queue,r,plan)
        end
        dispatch(f,queue)
    end
    function tactics.phase() return phase end
    -- What the record says a unit is doing.
    function tactics.doing(id)
        local job, mission = jobs[id], assigned[id]
        if job then return job.kind .. (job.state and ':' .. job.state or '') end
        return mission and mission.key
    end
    function tactics.forget(id)
        raid_retry[id]=nil
        evasion[id],progress[id],exposed[id],blocked_shots[id]=nil,nil,nil,nil
        assigned[id], jobs[id], resting[id], braced[id], shots[id] = nil, nil, nil, nil, nil
        fight_since[id], broke_at[id], rotated_at[id], march_slot[id], previous_ammo[id] = nil, nil, nil, nil, nil
    end
    function tactics.reset()
        S = {}
        raid_retry,pursued={},{}
        blocked_shots={}
        phase,march_slot,last_run,jobs,assigned=nil,{},false,{},{}
        march_at,empty_since,reserves,pressure_at=-60000,nil,nil,nil
        sector_state,previous_ammo,direction,pressure={},{},nil,nil
        evasion,progress,exposed,broke_at,rotated_at={},{},{},{},{}
        fight_since,braced,resting,shots,ignored={},{},{},{},{}
    end
    return tactics
end
