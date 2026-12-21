-- Hard-coded battle meters have no army-local setter. Observe the player's
-- actual earnings; never reset a native currency or replace a global rule.
local function new_quick_charge(bm, data, owner, fixed, command, report, standby, owns)
    local api, buttons, shown, charges, rolls, fired = {}, {}, {}, {}, {}, {}
    api.enabled, api.standby = not standby, standby
    owns = owns or function(u) return u:is_player_controlled() end
    local hidden, page, last_cast, serial = false, 1, -1000, 0
    local label, next_page, fit, tip
    local function context(expr)
        if not common or not common.get_context_value then return end
        local ok, v = pcall(common.get_context_value, 'CcoBattleRoot', '', 'PlayerArmyContext.' .. expr)
        if ok then return v end
    end
    local function number(v)
        if type(v)=='number' and v>=0 and v<100000000 then return v end
    end
    local function army()
        if hidden or not api.enabled or bm:is_multiplayer() or bm:is_replay() or not bm:is_conflict_phase()
            or bm:is_any_cutscene_running() then return end
        local a = bm:get_player_army()
        if a and a:is_player_controlled() and a:faction_key()==owner then return a end
    end
    -- In 9.0.6 ArmyAbilitiesList requires the pool flag, even for .Size.
    local function roster(ryze)
        local expr = ryze and 'ArmyAbilitiesList(true)' or 'ArmyAbilitiesList(false)'
        local n = number(context(expr .. '.Size'))
        local list = {}
        if not n or n>(api.mod_count or 0)+256 or n~=math.floor(n) then return list end
        for i=0,n-1 do
            local key = context(expr .. '.At(' .. i .. ').RecordKey')
            if type(key)=='string' and key~='' then list[key]=true end
        end
        return list
    end
    local function balance(a, ryze)
        local key = ryze and 'ryze_ability_bar_fill' or 'army_ability_bar_fill'
        local ok, v = pcall(function() if a:has_currency(key) then return a:currency_amount(key) end end)
        if ok and number(v) then return v end
        return number(context(ryze and 'ArmyAbilityCurrency(true)' or 'ArmyAbilityCurrency'))
    end
    -- Keep costs in native units. One point earned supplies ten fast points.
    -- Never count an unchanged sample twice. A native spend also reduces the
    -- available credit. The cap prevents stockpiling beyond the highest tier.
    local function credit(id, raw, cap)
        if not raw or not cap or cap<=0 then return end
        local c = charges[id] or {raw=0, value=0}
        local delta = raw - c.raw
        c.value = math.max(0, math.min(cap, c.value + (delta > 0 and delta*10 or delta)))
        c.raw, charges[id] = raw, c
        return c
    end
    local function weighted(tier, now)
        if rolls[tier] then return rolls[tier] end
        local total, choices = 0, {}
        for _, d in ipairs(data.casts) do
            if d.tier==tier then
                local weight = number(context('GodWeighting("' .. d.god .. '")'))
                if not weight then return end
                if weight>0 then
                    total = total+weight
                    choices[#choices+1] = {limit=total, def=d}
                end
            end
        end
        -- A private roll, without touching the campaign or battle random stream.
        if total<=0 then return end
        local seed = (now + tier*7919 + serial*65537) % 2147483647
        local value = ((seed*48271)%2147483647*48271%2147483647)/2147483647*total
        for _, v in ipairs(choices) do
            if value<v.limit then rolls[tier]=v.def; return v.def end
        end
        rolls[tier]=choices[#choices].def
        return rolls[tier]
    end
    local function pulse(a, race, amount, limits)
        if not amount then return end
        local ready = {}
        for _, p in ipairs(data.passives) do
            local goal = limits[p.tier]
            if p.race==race and goal and goal>0 and amount*10>=goal and amount<goal then
                ready[#ready+1]=p
            end
        end
        if #ready==0 then return end
        local armies = {}
        local ok_all, alliance = pcall(function() return bm:get_player_alliance() end)
        if ok_all and alliance and alliance.armies then
            local all = alliance:armies()
            for j = 1, all:count() do
                local cand = all:item(j)
                if cand:is_player_controlled() and cand:faction_key() == owner then
                    armies[#armies + 1] = cand
                end
            end
        end
        if #armies == 0 then armies[1] = a end
        for _, current_army in ipairs(armies) do
            local list = current_army:units()
            for i=1,list:count() do
                local u = list:item(i)
                if owns(u) and u:is_deployed() and u:number_of_men_alive()>0
                    and not u:is_routing() and not u:is_shattered() then
                    local owned, id = {}, tostring(u:unique_ui_id())
                    for _, k in pairs(u:owned_passive_special_abilities()) do owned[k]=true end
                    for _, p in ipairs(ready) do
                        local token = id .. ':' .. p.key
                        if owned[p.native] and owned[p.key] and not fired[token] then
                            local ok, sent = pcall(command,u,function(uc) uc:reset_ability_cooldown(p.key) end)
                            if ok and sent then fired[token]=true end
                        end
                    end
                end
            end
        end
    end
    local function options(a, update)
        local rows, status = {}, nil
        local normal, ryze = balance(a,false), balance(a,true)
        local main_list = roster(false)
        local ryze_list = ryze and roster(true) or {}
        local function add(d,c,cost)
            if c and cost>0 then rows[#rows+1]={def=d,bank=c,cost=cost} end
        end
        local function percent(amount, max)
            return math.min(100, math.floor(amount*1000/max)) .. '%'
        end
        if context('HasMurderousProwess')==true then
            local score, limit = number(context('MurderousProwessScore')), number(context('MurderousProwessThresh'))
            if score and limit and limit>0 then
                if update then pulse(a,'def',score,{limit}) end
                if score<limit then status='杀戮快充 · ' .. percent(score,limit) end
            end
        end
        local souls = context('HasRealmOfSouls')==true or
            context('ExHasUnitWithAbility("wh2_dlc09_faction_passive_realm_of_souls_tier_1")')==true
        local tier3
        if souls and normal then
            local limits = {}
            for i=1,3 do limits[i]=number(context('RealmOfSoulsThreshold('..i..')')) end
            tier3 = limits[3]
            if update then pulse(a,'tmb',normal,limits) end
            if tier3 and tier3>0 and normal<tier3 then status='灵魂快充 · '..percent(normal,tier3) end
        end
        local main_cap, ryze_cap = 300, 900
        for _, d in ipairs(data.casts) do
            local list = d.kind=='ryze' and ryze_list or main_list
            if list[d.base] or list[d.native] then
                if d.kind == 'ryze' and d.cost > ryze_cap then ryze_cap = d.cost
                elseif (d.kind == 'mark' or d.kind == 'god' or d.kind == 'prisoner') and d.cost > main_cap then
                    main_cap = d.cost
                end
            end
        end
        local daemon = context('HasReignOfChaos')==true or owner=='wh3_main_dae_daemon_prince'
        local c = credit('main',normal,main_cap)
        if daemon and c then
            status='混沌霸业 · '..math.floor(c.value)..'/'..main_cap
            for i=1,3 do
                if c.value>=i*100 then
                    local d=weighted(i,bm:time_elapsed_ms())
                    if d then add(d,c,i*100) end
                end
            end
        end
        local r = credit('ryze',ryze,ryze_cap)
        for _, d in ipairs(data.casts) do
            local list = d.kind=='ryze' and ryze_list or main_list
            if list[d.base] or list[d.native] then
                if d.kind=='waaagh' then
                    local limit = number(context('CurrentWaaaghThreshold'))
                    local points = number(context('CurrentWaaaghPoints'))
                    if points and limit and limit>0 then add(d,credit('waaagh',points,limit),limit) end
                elseif d.kind=='ryze' then add(d,r,d.cost)
                elseif d.kind=='ushabti' and souls and tier3 and tier3>0 and normal and normal<tier3
                       and not fired.ushabti then add(d,credit('ushabti',normal,tier3),tier3)
                elseif d.kind=='mark' or (not fixed and not daemon and (d.kind=='god' or d.kind=='prisoner')) then
                    add(d,c,d.cost)
                end
            end
        end
        table.sort(rows,function(x,y)
            if x.cost~=y.cost then return x.cost<y.cost end
            return x.def.key<y.def.key
        end)
        -- The hidden copies do not establish ownership. Require the original
        -- in the local army's live list both when drawing and when casting.
        if standby then
            for _,d in ipairs(data.ordinary or {}) do
                if main_list[d.native] or main_list[d.base] then rows[#rows+1]={def=d} end
            end
        end
        return rows,status
    end
    function api.bind(make, root, w, h, fit_text, set_help)
        fit,tip=fit_text,set_help
        local x,y=w-230,math.max(70,h-384)
        label=make(root,'quick_label','label',x,y,138,24,'','accent_sm',12)
        next_page=make(root,'quick_page','button',x+140,y,62,24,'›','active',12)
        tip(next_page,'下一页，末页点击返回第一页')
        label:SetVisible(false); next_page:SetVisible(false)
        for i=1,4 do
            buttons[i]=make(root,'quick_'..i,'button',x,y+26*i,202,24,'','active',12)
            buttons[i]:SetVisible(false)
        end
    end
    local function draw(rows, status)
        if not label then return end
        local pages=math.max(1,math.ceil(#rows/4))
        if page>pages then page=1 end
        label:SetVisible(#rows>0 or status~=nil)
        next_page:SetVisible(pages>1)
        if pages>1 then fit(next_page,page..'/'..pages..'›','active') end
        if status or #rows>0 then fit(label,status or '军队技能 · 点击施放','accent_sm') end
        shown={}
        for i,b in ipairs(buttons) do
            local x=rows[(page-1)*4+i]
            b:SetVisible(x~=nil)
            if x then
                local ready=not x.bank or x.bank.value>=x.cost
                local desc=x.def.target=='own' and '作用于本军' or x.def.target=='friend' and '对准镜头中心的己方单位'
                    or x.def.target=='enemy' and '对准镜头中心的可见敌军' or '施放到镜头中心'
                local suffix=ready and (x.def.target=='own' and '施放' or '镜头中心') or
                    (math.floor(x.bank.value*100/x.cost)..'%')
                fit(b,x.def.label..' · '..suffix,ready and 'enabled' or 'inactive')
                b:SetDisabled(not ready)
                local info=x.bank and ('快充 '..math.floor(x.bank.value)..' / '..x.cost..'，保留原版计量条。')
                    or '重复施放，不修改原按钮的冷却和次数。'
                tip(b,x.def.label..' · '..desc..'。'..info)
                if ready then shown[i]=x.def.key end
            end
        end
    end
    function api.tick()
        if not api.enabled then return end
        local a=army()
        if not a then draw({}); return end
        local rows,status=options(a,true)
        draw(rows,status)
        if api.announce and not status and #rows==0 then
            report('本军暂未识别到可额外施放的技能，交战中将持续检查')
        end
        api.announce=false
    end
    function api.toggle()
        if hidden then return end
        if standby and api.mod_count==nil and data.ordinary then
            api.mod_count=load_mod_catalog('army',data.ordinary) or 0
        end
        api.enabled=not api.enabled
        api.announce=api.enabled
        -- Do not reset charges, rolls, one-shot passives or the cast debounce
        -- when the player hides and reopens the tray.
        if not api.enabled then draw({}) end
    end
    local function target(a,d)
        -- 9.0.6 also requires a battle_vector for army-wide casts. Supply
        -- a live friendly unit position without depending on the camera.
        local focus
        if d.target~='own' then
            focus=bm:camera():target()
            if not focus then return end
        end
        if d.target=='ground' then return focus end
        local enemy=d.target=='enemy'
        local armies=enemy and bm:get_non_player_alliance():armies()
        local best, distance=nil,40
        for i=1,enemy and armies:count() or 1 do
            local list=(enemy and armies:item(i) or a):units()
            for j=1,list:count() do
                local u=list:item(j)
                if u:is_deployed() and u:number_of_men_alive()>0 and
                   ((enemy and u:is_valid_target() and u:is_visible_to_alliance(bm:get_player_alliance()))
                    or (not enemy and owns(u))) then
                    local p=u:position()
                    if p then
                        if d.target=='own' then return p end
                        local dist=p:distance_xz(focus)
                        if dist<distance then best,distance=p,dist end
                    end
                end
            end
        end
        return best
    end
    function api.click(id)
        local a=army()
        if not a then return end
        if id=='page' then page=page+1; draw(options(a,false)); return end
        local key=shown[tonumber(id)]
        local now=bm:time_elapsed_ms()
        if not key or now-last_cast<500 then return end
        local rows=options(a,false)
        for _, x in ipairs(rows) do
            local d=x.def
            if d.key==key and (not x.bank or x.bank.value>=x.cost) then
                local p=target(a,d)
                if not p then
                    report(d.target=='own' and '本军没有可用的在场部队' or '请把镜头中心移到有效目标上','danger')
                    return
                end
                last_cast=now
                local ok, res = pcall(function() return a:use_special_ability(d.key,p) end)
                if not ok or res==false then
                    report('游戏拒绝了军队技能施放','danger')
                    return
                end
                if x.bank then x.bank.value=x.bank.value-x.cost end
                if d.kind=='ushabti' then fired.ushabti=true end
                if d.tier then serial=serial+1; rolls={} end
                report('已请求施放 · '..d.label)
                break
            end
        end
        draw(options(a,false))
    end
    function api.stop() hidden=true; api.enabled=false; draw({}) end
    return api
end
