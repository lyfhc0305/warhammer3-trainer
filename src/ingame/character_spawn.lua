-- Keep only primitive IDs between campaign callbacks. Never create a character
-- from a typed key, or rely on a launcher list alone to prove a Mod is active.
local function create_character_spawn(env)
    local data = env.data or {stock={}, known={}, layouts={}}
    local api, reader = {}, {layouts=data.layouts}
    local agents = {general=true, champion=true, wizard=true, engineer=true,
        runesmith=true, spy=true, dignitary=true}
    local function valid(s)
        return type(s)=='string' and #s<=240 and s:match('^[%w_.%-]+$')
    end
    local function query(kind,key,field)
        if common and common.get_context_value then
            local ok,v=pcall(common.get_context_value,kind,key,field)
            if ok and v~=nil and v~='' then return v end
        end
        local ok,v=pcall(function() return cco(kind,key):Call(field) end)
        if ok then return v end
    end
    local function available(r)
        return agents[r.agent] and valid(r.id) and valid(r.unit)
            and (not r.mod or r.caste==(r.agent=='general' and 'lord' or 'hero'))
            and query('CcoAgentSubtypeRecord',r.id,'AssociatedUnitOverride.Key')==r.unit
            and query('CcoMainUnitRecord',r.unit,'IsOwned')==true
    end
    function reader.add(db,tab,rows,pack)
        for _,r in ipairs(rows) do
            if tab=='agent_subtypes_tables' then
                if valid(r.key) and not data.known[r.key] and not db.subtypes[r.key] then
                    r.pack=pack
                    db.subtypes[r.key]=r
                end
            elseif tab=='main_units_tables' then
                if valid(r.unit) and type(r.caste)=='string' and not db.castes[r.unit] then
                    db.castes[r.unit]=r.caste
                end
            elseif valid(r.agent_subtype_key) and r.agent_key then
                local k=r.agent_subtype_key
                local old=db.types[k]
                db.types[k]=(old and old~=r.agent_key) and 'ambiguous' or r.agent_key
            end
        end
    end
    function reader.resolve(db)
        local result,subtypes,eligible,rejected={},0,0,{}
        for key,s in pairs(db.subtypes) do
            subtypes=subtypes+1
            local caste=db.castes[s.associated_unit_override] or (data.castes and data.castes[s.associated_unit_override])
            local r={id=key,unit=s.associated_unit_override,agent=db.types[key],caste=caste,mod=s.pack,
                special=not s.auto_generate or s.cap==1 or s.recruitment_category=='legendary_lords'}
            if s.recruitable and s.can_gain_xp and agents[r.agent] and valid(r.id) and valid(r.unit)
                and r.caste==(r.agent=='general' and 'lord' or 'hero') then
                eligible=eligible+1
                if available(r) then
                    local name=query('CcoMainUnitRecord',r.unit,'Name')
                    r.label=type(name)=='string' and #name>0 and #name<512 and name:gsub('%c',' ') or key
                    result[#result+1]=r
                elseif #rejected<3 then
                    rejected[#rejected+1]={r.id,r.unit,r.caste,
                        query('CcoAgentSubtypeRecord',r.id,'AssociatedUnitOverride.Key'),
                        query('CcoMainUnitRecord',r.unit,'IsOwned')}
                end
            end
        end
        env.trace('resolve',subtypes,eligible,#result)
        if #result==0 and eligible>0 then
            for _,item in ipairs(rejected) do
                env.trace('rejected',item[1],item[2],item[3],item[4],item[5])
            end
        end
        return result
    end
    local function sorted(rows)
        table.sort(rows,function(a,b)
            if a.label==b.label then return a.id<b.id end
            return a.label<b.label
        end)
        return rows
    end
    api.stock=sorted(data.stock)
    function api.reset()
        api.mods,api.scanning,api.warning,api.pending=nil,false,false,nil
    end
    function api.scan()
        if api.scanning or api.pending then return end
        api.scanning=true
        local function step(fn)
            if not env.guard(fn) then
                api.mods,api.scanning,api.warning={},false,true
                env.refresh()
            end
        end
        local function later(fn,delay) env.callback(function() step(fn) end,delay) end
        local function done(rows,warning)
            api.mods,api.scanning,api.warning=sorted(rows),false,warning
            env.refresh()
        end
        later(function() create_group_index(env.trace,nil,nil,reader).load(later,done) end,0.01)
    end
    local function position(f,anchor)
        local owner,ch=f:name(),env.character()
        local x,y,region
        if anchor then
            assert(ch and not ch:is_null_interface() and ch:cqi()==anchor and ch:faction():name()==owner and not ch:is_wounded()
                and not ch:is_at_sea() and ch:has_region()
                and not (ch:has_military_force() and ch:military_force():is_armed_citizenry()),
                '请选中我方陆地角色，或取消选择后在首都附近生成')
            region=ch:region():name()
            x,y=cm:find_valid_spawn_location_for_character_from_position(owner,
                ch:logical_position_x(),ch:logical_position_y(),false,8)
        else
            assert(f:has_home_region(),'没有首都，请先选中我方陆地角色')
            region=f:home_region():name()
            x,y=cm:find_valid_spawn_location_for_character_from_settlement(owner,region,false,true,10)
        end
        assert(type(x)=='number' and x>=0 and type(y)=='number' and y>=0,'附近没有可用陆地，请换个位置')
        return region,x,y
    end
    local function existing(f,r)
        local seen={}
        local function inspect(faction)
            local list=faction:character_list()
            for i=0,list:num_items()-1 do
                local ch=list:item_at(i)
                if not ch:is_null_interface() and ch:character_subtype_key()==r.id then
                    assert(not r.special,'战役中已有该特殊角色（含受伤），已取消生成')
                    seen[ch:cqi()]=true
                end
            end
        end
        if r.special then
            local factions=cm:model():world():faction_list()
            for i=0,factions:num_items()-1 do inspect(factions:item_at(i)) end
        else inspect(f) end
        return seen
    end
    function api.spawn(r,anchor)
        local f=env.faction()
        assert(not api.pending and not env.busy(),'请等待上次操作完成')
        assert(cm:is_local_players_turn(true) and not env.prebattle(),'请在己方回合的战役地图上生成')
        assert(available(r),'角色未加载、关联兵种有变或未拥有，请核对 Mod 和 DLC')
        local owner,seen=f:name(),existing(f,r)
        local region,x,y=position(f,anchor)
        local job={}
        api.pending=job
        env.trace('spawn',owner,r.id,r.agent,region,x,y)
        local ok,err=pcall(function()
            if r.agent=='general' then
                local result=cm:create_force_with_general(owner,'',region,x,y,'general',r.id,
                    '','','','',false,function(cqi) job.cqi=cqi end)
                assert(result~=false,'游戏拒绝创建领主军队')
            else
                local agent=cm:create_agent(owner,r.agent,r.id,x,y,true)
                assert(agent and not agent:is_null_interface(),'游戏拒绝创建英雄')
                job.cqi=agent:cqi()
            end
        end)
        if not ok then api.pending=nil; error(err,0) end
        env.message('正在确认生成结果 · '..r.label)
        local attempts=0
        local function check()
            if api.pending~=job then return end
            attempts=attempts+1
            local verified=env.guard(function()
                local ch=job.cqi and not seen[job.cqi] and cm:get_character_by_cqi(job.cqi)
                if ch and not ch:is_null_interface() and ch:faction():name()==owner
                    and ch:character_subtype_key()==r.id and ch:character_type(r.agent)
                    and not ch:is_wounded() and (r.agent~='general' or ch:has_military_force()) then
                    api.pending=nil
                    env.message('已生成'..(r.agent=='general' and '领主军队' or '英雄')..' · '..r.label)
                elseif attempts<12 then env.callback(check,0.25)
                else error('未确认生成，请先检查地图，避免重复操作') end
            end)
            if not verified then api.pending=nil end
            if not api.pending then env.refresh() end
        end
        env.callback(check,0.15)
    end
    api.reset()
    return api
end
