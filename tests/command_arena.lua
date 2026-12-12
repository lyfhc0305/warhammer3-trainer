-- Symmetric, simultaneous 1 s approximation for comparing controllers. No engine code.
-- All controllers see the same units. Ground movement slides around the central
-- obstruction; only direct fire is obstructed. Death and rout resolve after both sides.
local function distance(a,b)
    return math.sqrt((a.x-b.x)^2 + (a.z-b.z)^2)
end
local function alive(units)
    local t={}
    for _,u in ipairs(units) do if not u.routing and u.men>0 then t[#t+1]=u end end
    return t
end
local function near(u,foes)
    local pick,range=nil,1e9
    for _,e in ipairs(foes) do
        local d=distance(u,e)
        if d<range then pick,range=e,d end
    end
    return pick,range
end
local function blocked(u,e)
    if not obstacle then return false end
    local dx,dz=e.x-u.x,e.z-u.z
    local k=math.min(1,math.max(0,-(dx*u.x+dz*u.z)/math.max(1,dx*dx+dz*dz)))
    return (u.x+dx*k)^2+(u.z+dz*k)^2<obstacle^2
end

-- A second sparring partner in addition to native_proxy. Inspired by the extracted
-- distance bands, charge percentage, group volleys and capacity. No claim of parity.
local function group_orders(us,foes)
    local shots,contact,aims,loads=0,0,{},{}
    for _,u in ipairs(us) do
        local e,d=near(u,foes)
        aims[u]={e=e,d=d}
        if u.fighting then contact=contact+1
        elseif u.ammo>0 and d<=u.reach then shots=shots+1 end
    end
    for _,u in ipairs(us) do
        local best,d=aims[u].e,aims[u].d
        local bow=u.ammo>0 and not u.fighting
        local hold=shots>=2 and contact/#us<.3 and d>90 and d<300
        local score=-1
        for _,e in ipairs(foes) do
            local r=distance(u,e)
            if not bow or r<=u.reach then
                local weight=(e.value/500)^.35*(1.6-e.hp*.6)
                if e.ammo>0 and (bow or u.cavalry) then weight=weight*1.8 end
                if u.cavalry and e.spear and not e.fighting then weight=weight*.42 end
                if u.spear and e.large then weight=weight*1.6 end
                if bow and u.direct and blocked(u,e) then weight=0 end
                local s=weight/(1+(loads[e] or 0)*(bow and .22 or .8))/(1+r/65)
                if s>score then score,best=s,e end
            end
        end
        loads[best]=(loads[best] or 0)+1
        if hold and not bow and not u.cavalry then orders[u.id]={kind='halt'}
        else orders[u.id]={kind='attack',target=best,run=d<220 or u.cavalry,melee_mode=not bow} end
    end
end
local function move(u)
    local o=orders[u.id]
    local target=o and (o.kind=='move' and o or o.target)
    u.moved=0
    u.aimed_at=o and o.target
    if target and target.routing then orders[u.id]=nil;u.idle=true;return end
    if not target or u.fighting then return end
    local d=distance(u,target)
    if d<.1 and o.kind=='move' then u.idle=true;orders[u.id]=nil;return end
    if d<.1 or (o.target and u.ammo>0 and not o.melee_mode and d<=u.reach
        and not (u.direct and blocked(u,target))) then return end
    local speed=math.min(d,o.run and u.speed or u.walk)
    local dx,dz=(target.x-u.x)/d,(target.z-u.z)/d
    local nx,nz=u.x+dx*speed,u.z+dz*speed
    if obstacle and nx^2+nz^2<obstacle^2 then
        local side=u.x>=0 and 1 or -1
        nx,nz=u.x+side*speed,u.z
    end
    u.nx,u.nz,u.moved=nx,nz,speed
end
local function contacts(units)
    for _,u in ipairs(units) do
        u.x,u.z=u.nx or u.x,u.nz or u.z
        u.nx,u.nz=nil,nil
        u.was_melee,u.fighting,u.shot_at,u.loss=u.fighting,false,false,0
    end
end
local function clear(u,e,team)
    if not u.direct then return true end
    if blocked(u,e) then return false end
    local dx,dz=e.x-u.x,e.z-u.z
    local length=math.max(1,distance(u,e))
    for _,other in ipairs(team) do
        if u~=other then
            local x,z=other.x-u.x,other.z-u.z
            local along=(x*dx+z*dz)/length
            if along>0 and along<length-6 and math.abs(x*dz-z*dx)/length<12 then return false end
        end
    end
    return true
end
local function blows(units,foes)
    for _,u in ipairs(units) do
        local close,d=near(u,foes)
        local o=orders[u.id]
        local e=o and o.target or nil
        if not e or e.routing then e=close end
        u.fighting=d<=11
        local pain=0
        if u.fighting then
            if distance(u,e)>11 then e=close end
            local bonus=e.large and u.vs_large or u.vs_inf
            if not u.was_melee and u.moved>3 and not (u.large and e.spear) then bonus=bonus+u.charge end
            local hit=math.max(.08,math.min(.90,(35+u.attack+bonus-e.defence)/100))
            local models=u.initial==1 and (e.large and 1 or u.splash) or u.men^.75
            pain=hit*models*((u.damage+bonus)*math.max(.2,1-e.armour*.0075)+u.ap)/u.interval
        elseif u.ammo>0 and u.moved<1 and clock>=u.reload then
            local explicit=o and o.kind=='attack' and not o.melee_mode
            if not explicit or distance(u,e)>u.reach then e=close; explicit=false end
            if (explicit or u.behaviours.fire_at_will) and distance(u,e)<=u.reach
                and clear(u,e,units) then
                pain=u.men*u.missile*.39*(1-e.block/100)*math.max(.35,1-e.armour*.005)
                u.ammo=u.ammo-1
                u.reload=clock+u.cadence
                e.shot_at=true
            end
        end
        e.loss=e.loss+pain
    end
end
local function resolve(units)
    for _,u in ipairs(units) do
        u.hp=math.max(0,u.hp-u.loss/(u.hp_each*u.initial))
        u.men=math.max(1,math.ceil(u.hp*u.initial))
        u.wavering=u.hp<.33
        if u.hp<=.18 then u.routing=true;u.leaving=true;u.fighting=false;orders[u.id]=nil end
    end
end
local function power(units)
    local p=0
    for _,u in ipairs(units) do if not u.routing then p=p+u.value*u.hp end end
    return p
end
function duel(general,opponent,limit,underdog,advantage)
    local p,e=player_armies[1].items,enemy_armies[1].items
    local initial,theirs=power(p),power(e)
    assert(initial>0 and theirs>0)
    -- This validates the fixture only. Both sides use the same movement,
    -- damage, break and time rules at every budget ratio.
    assert(not (underdog and advantage))
    assert((underdog and initial<theirs) or (advantage and initial>theirs)
        or (not underdog and not advantage and initial==theirs))
    local duration=0
    for t=1,limit do
        duration=t
        local left,right=alive(p),alive(e)
        if #left==0 or #right==0 then break end
        clock=1000*t
        general.tick()
        if opponent=='groups' then group_orders(right,left)
        else
            -- native_proxy uses +z for the direction of attack. Rotate its frame
            -- for the opposing army, then rotate only its position orders back.
            for _,team in ipairs({left,right}) do for _,u in ipairs(team) do u.z=-u.z end end
            native_proxy.tick(right,left)
            for _,team in ipairs({left,right}) do for _,u in ipairs(team) do u.z=-u.z end end
            for _,u in ipairs(right) do
                local o=orders[u.id]
                if o and o.z then o.z=-o.z end
            end
        end
        for _,u in ipairs(left) do move(u) end
        for _,u in ipairs(right) do move(u) end
        contacts(left);contacts(right)
        blows(left,right);blows(right,left)
        resolve(left);resolve(right)
    end
    return power(p)/initial,power(e)/theirs,duration,general.counts().orders
end
