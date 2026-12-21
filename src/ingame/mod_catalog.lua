-- Read plain localisation fields only. Validate a complete section before
-- exposing any of it to the UI. The preloader never supplies executable Lua.
local function load_mod_catalog(kind, catalog)
    if not catalog or (kind=='buff' and #catalog==0) then return end
    while #catalog>0 and catalog[#catalog].mod_token and not catalog[#catalog].original do catalog[#catalog]=nil end
    for i,d in ipairs(catalog) do if d.original then catalog[i]=d.original end end
    local function loc(key)
        for _,host in ipairs({common or false,effect or false}) do
            if host and host.get_localised_string then
                local ok,s=pcall(host.get_localised_string,key)
                if ok and type(s)=='string' and s~='' and s~=key then return s end
            end
        end
    end
    local function key(s)
        assert(#s<=240 and s:match('^[%w_.%-]+$'),'无效记录键')
        return s
    end
    local function keys(s)
        local result={}
        for v in s:gmatch('[^,]+') do result[#result+1]=key(v) end
        return result
    end
    local function icon(s)
        if s:match('^ui/') and not s:find('%.%.') then return s end
        return ''
    end
    local function parse()
        local prefix='wh3pt_mod_'..kind
        local header=loc(prefix..'_manifest')
        if not header then return end
        local n,tag=header:match('^1|9%.0%.6|(%d+)|([0-9a-f]+)$')
        n=tonumber(n)
        assert(n and n<=(kind=='army' and 128 or 4096) and #tag==16,'目录版本不符')
        local rows,seen,base={},{},{}
        for i,d in ipairs(catalog) do
            if kind=='gear' then base[d.id]=i
            elseif kind=='army' then seen[d.native]=true
            else seen[d.id]=true end
        end
        for i=1,n do
            local line=loc(prefix..'_'..tag..'_'..i)
            assert(line and #line<=16384 and line:match('|$'),'目录缺失')
            local v={}
            for part in line:gmatch('([^|]*)|') do v[#v+1]=part end
            assert(#v==(kind=='gear' and 15 or kind=='army' and 6 or 12) and not seen[key(v[1])] and v[3]~='' and v[4]~='','目录条目无效')
            local d={id=v[1],label=v[3],mod=v[4],mod_token=tag}
            if kind=='army' then
                assert(v[2]:match('^wh3pt_mod_repeat_[0-9a-f]+$') and #v[2]==33 and not seen[v[2]]
                    and not v[1]:lower():match('^wh3pt_') and not key(v[5]):lower():match('^wh3pt_')
                    and ({own=true,ground=true,friend=true,enemy=true})[v[6]],'军队技能键无效')
                d.native,d.key,d.base,d.target=v[1],v[2],v[5],v[6]
                seen[d.key]=true
            elseif kind=='gear' then
                assert(v[2]:match('^wh3pt_mod_anc_[0-9a-f]+$') and #v[2]==34 and not v[1]:match('^wh3pt_'),'装备键无效')
                d.native_key,d.slot,d.slot_label,d.slot_order=v[2],key(v[5]),v[6],assert(tonumber(v[7]))
                d.rarity,d.rarity_label,d.rarity_short,d.rarity_rank=key(v[8]),v[9],v[10],assert(tonumber(v[11]))
                -- Older preload catalogs ranked crafted gear below legendary.
                if d.rarity=='crafted' then d.rarity_label,d.rarity_short,d.rarity_rank='锻造金装','金装',4 end
                d.icon,d.frame,d.faction_set=icon(v[12]),icon(v[13]),v[14]
                d.details='Mod · '..d.mod..'\n'..v[15]
            else
                assert(v[1]:match('^m_[0-9a-f]+$') and #v[1]==14,'Buff 键无效')
                d.key,d.group,d.tags,d.hint=key(v[2]),'Mod '..v[5],v[6],v[7]
                d.ability='wh3pt_buff_'..d.id
                d.effect=d.ability..'_effect'
                d.native_phases,d.native_single,d.native_multi,d.native_self=keys(v[8]),keys(v[9]),keys(v[10]),keys(v[11])
                d.aliases=keys(v[12])
                for _,id in ipairs(d.aliases) do assert(id:match('^m_[0-9a-f]+$') and #id==14) end
                assert(#d.native_phases>0 and d.hint~='','Buff 效果缺失')
            end
            seen[d.id],rows[i]=true,d
        end
        for _,d in ipairs(rows) do
            local index=base[d.id]
            if index then
                d.original=catalog[index]
                catalog[index]=d
            else
                catalog[#catalog+1]=d
            end
        end
        return n
    end
    local ok,result=pcall(parse)
    if not ok then
        (ModLog or out)('[WH3PT] Mod '..kind..' 预加载失败 '..tostring(result))
        return false
    end
    return result
end
