-- This closure belongs to one Workshop Lua VM. Keep model identifiers, user
-- input and saved values separate from translated presentation strings.
local WL = (function()
    -- TRANSLATIONS
    -- GAME_DATA
    local api, lang, cache, buckets, protected = {}, nil, {}, {}, {}
    local sub, byte = string.sub_lua or string.sub, string.byte_lua or string.byte
    local find, lower = string.find_lua or string.find, string.lower_lua or string.lower
    local function raw(key)
        for _, host in ipairs({common or false, effect or false}) do
            if host and host.get_localised_string then
                local ok, s = pcall(host.get_localised_string, key)
                if ok and type(s)=='string' and s~='' and s~=key and not find(s,'[INVALID',1,true) then
                    return s
                end
            end
        end
    end
    local function native(key)
        if not key or key=='' then return end
        if cache[key] then return cache[key] end
        local s = raw(key)
        if not s then return end
        for i=1,3 do
            if not find(s,'{{tr:',1,true) then break end
            s = s:gsub('{{tr:([^{}]+)}}',function(id)
                return raw(id) or raw('ui_text_replacements_localised_text_'..id)
            end)
        end
        if find(s,'{{',1,true) then return end
        s = s:gsub('%[%[.-%]%]',''):gsub('\\n','\n'):gsub('^%s+',''):gsub('%s+$','')
        if s=='' then return end
        cache[key], protected[s] = s, true
        return s
    end
    api.native = native
    local function detect()
        local score, count = 0, 0
        for _, p in ipairs({
            {'shortcut_localisation_onscreen_p','暂停','暫停'},
            {'uied_component_texts_localised_string_button_save_Tooltip_40025','保存','儲存'},
            {'land_units_onscreen_name_wh_main_emp_inf_spearmen_0','长矛兵','長矛兵'},
            {'land_units_onscreen_name_wh_main_emp_inf_swordsmen','剑士','劍士'},
        }) do
            local v = raw(p[1])
            if v then
                count = count+1
                if v==p[2] then score=score+1 elseif v==p[3] then score=score-1 end
            end
        end
        if count>0 then
            if score<0 then return 'zh' elseif score>0 then return 'cn' else return 'en' end
        end
    end
    local confirmed=false
    local function configure()
        if confirmed then return true end
        -- The engine can expose localization after the script loads. Show English
        -- until a real answer arrives, then retry at the next UI entry point.
        local result=detect()
        confirmed=result~=nil
        result=result or 'en'
        if result==lang then return confirmed end
        lang,buckets=result,{}
        if lang=='cn' then return true end
        local index = lang=='zh' and 1 or 2
        for k,pair in pairs(translations) do
            local head=sub(k,1,3)
            local group=buckets[head] or {}
            group[#group+1]={k,pair[index]}
            buckets[head]=group
        end
        for _,group in pairs(buckets) do
            table.sort(group,function(a,b) return #a[1]>#b[1] end)
        end
        return confirmed
    end
    local punctuation={['：']=': ',['，']=', ',['。']='.', ['、']=', ',['（']='(',['）']=')',
                       ['「']='"',['」']='"',['『']='"',['』']='"',['～']='–',['　']='  ',['；']=', '}
    local function han(s,i)
        local b=byte(s,i)
        return b and b>=228 and b<=233
    end
    local function text(s)
        if not lang or lang=='cn' or type(s)~='string' or s=='' or protected[s] then return s end
        local pair=translations[s]
        if pair then return pair[lang=='zh' and 1 or 2] end
        if not find(s,'[\228-\233]') then return s end
        if lang=='en' then
            local n=s:match('^(%d+) 项$')
            if n then return n end
            local total,page,selected=s:match('^(%d+)项  ([%d/]+)页  已选(%d+)$')
            if total then return total..' · '..page..' · ✓ '..selected end
        end
        -- Match the longest complete phrase. Never replace a character inside
        -- an unknown unit, character or mod name. Keep all numbers and icons.
        local out,i,start={},1,1
        while i<=#s do
            local b=byte(s,i)
            local size=b<128 and 1 or b<224 and 2 or b<240 and 3 or 4
            local head=sub(s,i,i+2)
            local group=buckets[head]
            local value
            if group and (i<4 or not han(s,i-3)) then
                for _,v in ipairs(group) do
                    local n=#v[1]
                    if sub(s,i,i+n-1)==v[1] and not han(s,i+n) then
                        size,value=n,v[2]
                        break
                    end
                end
            end
            if not value and lang=='en' then value=punctuation[head] end
            if value then
                out[#out+1]=sub(s,start,i-1)
                if lang=='en' and group then
                    if i>1 and sub(s,i-1,i-1):match('[%d%%]') and not value:match('^%s') then value=' '..value end
                    if sub(s,i+size,i+size):match('%d') and not value:match('%s$') then value=value..' ' end
                end
                out[#out+1]=value
                start=i+size
            end
            i=i+size
        end
        out[#out+1]=sub(s,start)
        return table.concat(out)
    end
    api.text=text
    local compact={'All','Melee','Shot','Rush','Def','Res','Ld','Set','Move','Hide','Magic','Heal','Life','Gold','Civic','Army'}
    function api.group(index,group)
        return lang=='en' and compact[index] or group
    end
    function api.find(s,q,first,plain)
        local term=lower(q)
        return find(lower(s),term,first,plain) or find(lower(text(s)),term,first,plain)
    end
    local function translated_effect(recipe)
        local s=native('effects_description_'..recipe[1])
        if not s then return end
        local value=recipe[2]
        local sign=tonumber(value)>0 and '+'..value or value
        s=s:gsub('%%%+n',sign):gsub('%%n',value):gsub('%%%%','%%')
        local scope=recipe[3]~='' and native('campaign_effect_scopes_localised_text_'..recipe[3])
        if scope and not find(s,scope,1,true) then s=s..' '..scope end
        return s
    end
    local done={}
    function api.gear(items)
        if done.gear or not configure() or lang=='cn' then return end
        done.gear=true
        local function line(s)
            local recipe=records.effects[s]
            return recipe and translated_effect(recipe) or text(s)
        end
        for _,d in ipairs(items) do
            if not d.mod then
                d.label=native('ancillaries_onscreen_name_'..d.id) or d.label
                local details={}
                for part in (d.details or ''):gmatch('[^\n]+') do
                    local n,rest=part:match('^套装【.-】（(%d+)件）：(.+)$')
                    if n and d.set_key then
                        local set=native('ancillary_sets_name_'..d.set_key:gsub('^wh3pt_set_','')) or d.set_label
                        details[#details+1]=text('套装')..' '..(set or '')..' ('..n..')'
                        for effect in (rest..'；'):gmatch('(.-)；') do details[#details+1]=line(effect) end
                    elseif records.effects[part] or part:match('^战旗效果') then
                        details[#details+1]=line(part)
                    end
                end
                local lore=native('ancillaries_colour_text_'..d.id)
                if lore then details[#details+1]=lore end
                if #details>0 then d.details=table.concat(details,'\n') end
            end
        end
    end
    local function buffs(items)
        if done.buffs then return end
        done.buffs=true
        local words={}
        for name,key in pairs(stats) do
            words[name]=native('unit_stat_localisations_onscreen_name_'..key)
        end
        for _,d in ipairs(items or {}) do
            if d.attr then
                local s=native('unit_attributes_bullet_text_'..d.attr)
                if s then
                    local title,hint=s:match('^(.-)||(.*)$')
                    words[d.label]=title or s
                    d.label,d.hint=title or s,hint or title or s
                end
            end
        end
        for _,d in ipairs(items or {}) do
            if d.ability and not d.mod then
                local title=native('unit_abilities_onscreen_name_'..d.key)
                if title then d.label=title..(d.label:match(' · %d+$') or '')
                elseif d.key=='wh3_cp1_unit_passive_spotters' then d.label=text(d.label) end
                local parts={}
                for s in (d.hint..'、'):gmatch('(.-)、') do
                    local name,amount=s:match('^(.-)(%+[%d%.%%]+)$')
                    parts[#parts+1]=name and (words[name] or text(name))..' '..amount or words[s] or text(s)
                end
                d.hint=table.concat(parts,lang=='zh' and '、' or ', ')
            end
        end
    end
    function api.campaign(data)
        if done.campaign or not configure() or lang=='cn' then return end
        done.campaign=true
        for _,d in ipairs(data.resources) do d.label=native(d.loc) or d.label end
        local categories=data.elite_categories
        local groups={}
        for id,parent in pairs(categories.groups) do
            local name=native('ui_unit_groupings_onscreen_'..id)
            if name then
                if groups[name]~=nil and groups[name]~=parent then groups[name]=false
                else groups[name]=parent end
            end
        end
        for name,parent in pairs(groups) do categories.classes[name]=parent or nil end
        for id,row in pairs(categories.parents) do
            row.label=native('ui_unit_group_parents_onscreen_name_'..id) or row.label
        end
        for _,d in ipairs(data.units) do
            local title=native(d.loc)
            if title then d.label=title..(d.label:match(' · .+$') or '') end
            local cat=categories.parents[d.category]
            if cat then d.category_label=cat.label end
            d.unit_type=native(records.names[d.unit_type]) or d.unit_type
            local desc,base=(d.details or ''):match('^(.-)(\n基础属性.*)$')
            if desc then d.details=(native(records.names[desc]) or desc)..base end
        end
    end
    function api.buffs(items)
        if configure() and lang~='cn' then buffs(items) end
    end
    function api.battle(items,quick)
        if not configure() or lang=='cn' then return end
        buffs(items)
        for _,d in ipairs(quick.casts or {}) do
            d.label=native('unit_abilities_onscreen_name_'..d.base) or d.label
        end
    end
    return api
end)()
