-- Optional elite catalog from the game's loaded localisation records.
-- No external scripts, file probes or execution of the catalog as Lua.
local function read_preloaded_elites(strategic,setting)
    local function loc(key)
        for _,api in ipairs({common or false,effect or false}) do
            if api and api.get_localised_string then
                local ok,text=pcall(api.get_localised_string,key)
                if ok and type(text)=='string' and text~='' and text~=key then return text end
            end
        end
    end
    local header=loc('wh3pt_mod_elites_manifest')
    if not header then return {} end
    local game,n,tag=header:match('^1|([%d.]+)|(%d+)|([0-9a-f]+)$')
    n=tonumber(n)
    assert(n and n>=1 and n<=2048 and #tag==16 and strategic.build and game==strategic.build.game,
           '预加载包版本不符')
    local seen,rows={},{}
    local sub=string.sub_lua or string.sub
    for _,key in ipairs(strategic.base_unit_ids or {}) do seen[key]=true end
    local function id(s)
        return #s>0 and #s<=230 and s:match('^[%w_.%-]+$') and not s:match('^wh3pt_')
    end
    local function record(key)
        local ok,result=pcall(common.get_context_value,'CcoMainUnitRecord',key,'Key')
        return ok and result==key
    end
    for i=1,n do
        local line=loc('wh3pt_elites_'..tag..'_'..i)
        assert(line and #line<=16384 and sub(line,-1)=='|','预加载目录不完整')
        local v={}
        for part in line:gmatch('([^|]*)|') do v[#v+1]=part end
        assert(#v==14 and id(v[1]) and not seen[v[1]] and v[2]~=''
            and v[3]:match('^land_units_onscreen_name_[%w_.%-]+$') and id(v[5])
            and v[6]:match('^%-?%d+$') and v[9]:match('^%-?%d+$') and v[10]:match('^%-?%d+$')
            and (v[14]=='0' or v[14]=='1'),'预加载条目无效')
        local key,private=v[1],'wh3pt_ror_'..v[1]
        assert(record(key) and record(private),'预加载原兵种或副本缺失 '..key)
        -- An earlier save can have active capacity bonuses on the original.
        -- Let its normal stock manager unwind them before switching rosters.
        if cm:get_saved_value(setting('mod_ror_managed',key))==true
            or (tonumber(cm:get_saved_value(setting('mod_ror_cap',key))) or 0)>0 then
            error('本档仍有原池加成，请关闭精英解锁，等撤销完成后存档重读')
        end
        seen[key]=true
        local rules={}
        for rule in v[12]:gmatch('[^;]+') do
            local f,c=rule:match('^([%w_.%-]*),([%w_.%-]*)$')
            assert(f and (f~='' or c~=''),'预加载阵营条件无效')
            rules[#rules+1]={faction=f~='' and f or nil,subculture=c~='' and c or nil}
        end
        local icon=v[11]
        if not icon:match('^ui[/\\]') or icon:match('%.%.') then icon='' end
        rows[#rows+1]={preloaded=true,id=key,native_key=private,mod=v[2],loc=v[3],label=v[4],shanhai=v[14]=='1',
            category=v[5],category_order=tonumber(v[6]),category_label=v[7],unit_type=v[8],
            recruitment_cost=tonumber(v[9]),upkeep_cost=tonumber(v[10]),icon=icon,
            eligibility=rules,details=v[13]..'\n预加载独立精英。原生招募使用独立副本。'}
    end
    return rows
end
