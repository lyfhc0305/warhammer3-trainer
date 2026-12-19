-- Live third-party units. All campaign interfaces are scoped to a single callback.
-- Only original IDs already present in this session may reach the game.
local function create_runtime_elites(env)
    local api, M, units = {}, env.model, env.units
    local static_count, base = env.static_count, {}
    for _, key in ipairs(env.base_ids or {}) do base[key] = true end
    local preloaded={}
    for i=1,static_count do
        local def=units[i]
        if def.preloaded then preloaded[def.id]=def end
    end
    local sub = string.sub_lua or string.sub
    local function candidate(key)
        if type(key) ~= 'string' or #key > 240 or base[key] or preloaded[key] or sub(key, 1, 6) == 'wh3pt_'
            or not key:match('^[%w_.%-]+$') then return false end
        -- Suppress computed copies only when their original is a vanilla unit.
        local original = key:match('^ppm%d+_(.+)$') or key:match('^meg_ancient_(.+)$')
            or key:match('^meg_mature_(.+)$') or key:match('^meg_growing_(.+)$')
            or key:match('^meg_titan_(.+)$')
        return not (original and base[original])
    end
    local function query(kind, key, field)
        if common and common.get_context_value then
            local ok, value = pcall(common.get_context_value, kind, key, field)
            if ok and value ~= nil then return value end
        end
        return cco(kind, key):Call(field)
    end
    local function field(key, prop)
        local ok, result = pcall(query, 'CcoMainUnitRecord', key, prop)
        if ok then return result end
        return nil
    end
    local function text(key, prop)
        local s = field(key, prop)
        if type(s) == 'string' and s ~= '' then return s end
    end
    function api.valid(key)
        return (preloaded[key] or candidate(key)) and field(key,'Key') == key and field(key,'IsOwned') == true
            and field(key,'IsNaval') == false and field(key,'UnitDetailsContext.IsCharacter') ~= true
    end
    local function flags()
        local function read_list(kind, key, expression)
            -- CA campaign scripts enumerate via cco():Call. Some versions of
            -- common.get_context_value expose only scalar query results.
            local rows
            if type(cco)=='function' then
                local ok, result=pcall(function() return cco(kind,key):Call(expression) end)
                if ok and type(result)=='table' then rows=result end
            end
            if not rows then rows=query(kind, key, expression) end
            if type(rows) ~= 'table' or #rows == 0 or #rows > 25000 then return nil end
            local result, seen_base = {}, false
            for i=1,#rows do
                local ok, id = pcall(function() return rows[i]:Call('Key') end)
                if ok and type(id)=='string' then
                    if base[id] then seen_base = true
                    elseif candidate(id) then result[id] = true end
                end
            end
            if seen_base then return result end
        end
        local ok, result = pcall(read_list, 'CcoCampaignRoot', '', 'DatabaseRecords("CcoMainUnitRecord").Filter(IsRenown)')
        if ok and result then return result end
        ok, result = pcall(read_list, 'CcoMainUnitRecord', 'wh_main_emp_inf_swordsmen', 'RecordList.Filter(IsRenown)')
        if ok then return result end
    end
    local function discover_pool(f, keys, own)
        if not f or f:is_null_interface() or (f.is_dead and f:is_dead()) or not f.mercenary_pool then return end
        local pool = f:mercenary_pool()
        if not pool or pool:is_null_interface() then return end
        local list = pool:mercenary_pool_units()
        for i=0,list:num_items()-1 do
            local entry = list:item_at(i)
            if entry and not (entry.is_null_interface and entry:is_null_interface()) then
                local record = entry:unit_record()
                local key = record and not (record.is_null_interface and record:is_null_interface()) and record:key()
                if key and candidate(key) then
                    local caste = record.caste and record:caste()
                    if caste ~= 'lord' and caste ~= 'hero' then
                        local row = keys[key] or {}
                        row.pool = true
                        if own then
                            row.local_pool = true
                            row.duplicate = row.stock ~= nil
                            row.stock, row.max = entry:unit_count(), entry:current_max_units()
                        end
                        keys[key] = row
                    end
                end
            end
        end
    end
    local function new_index()
        return create_group_index(env.trace,env.categories,env.pools)
    end
    local groups=new_index()
    local function price_info(key)
        local n=tonumber(field(key,'BaseCost'))
        if n and n>0 and n<=2147483647 and n==math.floor(n) then return n end
        local why=n==0 and '基础招募费为 0' or '基础招募费不可用'
        return 0,why..'，暂不可动态招募','暂不可招募'
    end
    local function describe(key,row,index)
        if not api.valid(key) then return end
        local flagged = field(key,'IsRenown')
        if flagged ~= true and not row.pool then return end
        local icon = text(key, 'IconPath')
        if icon and (not icon:match('^ui[/\\]') or icon:match('%.%.')) then icon = nil end
        local pooled = not row.local_pool or (not row.duplicate and row.max >= 0 and row.stock >= 0)
        local note = flagged and '游戏精英标记' or '雇佣池候选，可能包含其他招募类型'
        if row.duplicate then note = note .. ' · 重复池位暂停写入' end
        local class_name=text(key,'ClassName') or ''
        local category=index.category(key,class_name)
        local cost,hint,notice=price_info(key)
        return {id=key, native_key=key, runtime=true, mod=note, local_pool=row.local_pool,
            can_stock=pooled, flagged=flagged==true, icon=icon, label=text(key,'Name') or key,
            category=category and category.id or 'other', category_order=category and category.order or 999,
            category_label=category and category.label or '其他',
            unit_type=class_name, recruitment_cost=cost, price_hint=hint, price_notice=notice,
            upkeep_cost=tonumber(field(key,'Upkeep')) or 0,
            details=key
                .. '\n原池招募会解除玩家的事件锁并提高上限。有招募组的兵种只在原池招募。缺组时可使用动态招募。'}
    end

    local scanning, queued, live = false, false, {}
    -- Pending engine writes must survive replacement of the display rows by a rescan.
    local state, registering = {}, nil
    local initial, pending_choices = true, nil
    function api.profile(choices)
        if initial and (scanning or not next(preloaded)) then pending_choices = choices end
    end
    local function set_tracked(active)
        local key = env.setting('mod_ror', 'tracked')
        if (cm:get_saved_value(key) == true) ~= active then
            cm:set_saved_value(key, active)
        end
    end
    local function scan(force)
        if scanning then
            if force then queued='reload' elseif not queued then queued=true end
            return
        end
        scanning, M.mod_scanning = true, true
        -- Build a replacement off to the side. Clicks during a rescan can
        -- still see the previous complete index, never a half-read one.
        local index=force and new_index() or groups
        local keys, order, found, names = {}, {}, {}, {}
        local fi, ki, incomplete = 1, 1, false
        local function later(fn,delay)
            env.callback(function()
                local ok, err = pcall(fn)
                if not ok then
                    scanning, queued, M.mod_scanning = false, false, false
                    M.mod_scan_warning = true
                    env.trace('mod scan failed', tostring(err))
                    env.refresh()
                end
            end,delay)
        end
        local function finish()
            local replaced=index~=groups
            groups=index
            incomplete=incomplete or groups.warning()
            for i=#units,static_count+1,-1 do units[i]=nil end
            live = {}
            local flagged, selected, uncategorized, has_tracked = 0, false, 0, false
            for _, def in ipairs(found) do
                units[#units+1] = def
                def.index = #units
                live[def.id] = def
                if def.flagged then flagged=flagged+1 end
                if def.category=='other' then uncategorized=uncategorized+1 end
                if pending_choices then
                    local key=env.setting('mod_ror_stock',def.id)
                    local want=pending_choices[def.id]==true
                    if (cm:get_saved_value(key)==true)~=want then cm:set_saved_value(key,want) end
                end
                local on=env.active_pick(def)
                M.native_selected[def.id] = on
                def.managed = cm:get_saved_value(env.setting('mod_ror_managed',def.id)) == true
                local cap_grant = tonumber(cm:get_saved_value(env.setting('mod_ror_cap', def.id))) or 0
                if on or def.managed or cap_grant > 0 then has_tracked = true end
                local st=state[def.id]
                if st then
                    if replaced and on and not st.native and not (registering and registering.id==def.id) then
                        local route=groups.match(def.id,env.faction())
                        -- Retry only with new evidence. A second unreadable
                        -- scan must not submit another speculative insertion.
                        if route and not route.unconfirmed then
                            st.resolved,st.route,st.failed=nil,nil,nil
                            st.dynamic,st.pool_error=nil,nil
                        end
                    end
                    if st.route and st.route.missing_source and on and not st.native then
                        incomplete,def.missing_source=true,true
                    end
                    st.unlocked=nil
                    def.dynamic,def.pool_error=st.dynamic,st.pool_error
                    def.custom=st.custom
                end
                selected = selected or on or def.managed
            end
            initial, pending_choices = false, nil
            set_tracked(has_tracked)
            env.update_tabs()
            M.mod_flags, M.mod_candidates = flagged, #found-flagged
            M.mod_scan_warning = incomplete
            scanning, M.mod_scanning = false, false
            env.trace('mod scan done', flagged, #found-flagged, incomplete)
            env.trace('mod categories matched', #found-uncategorized, 'other', uncategorized)
            if selected then env.sync(force)
            elseif force then env.message('已重扫，识别到 '..#found..' 个 Mod 兵种') end
            env.refresh()
            if queued then
                local reload=queued=='reload'
                queued=false
                api.request(reload)
            end
        end
        local function details()
            for _=1,16 do
                local key=order[ki]
                if not key then return finish() end
                ki=ki+1
                local ok, def = pcall(describe,key,keys[key],index)
                if ok and def then found[#found+1]=def elseif not ok then incomplete=true end
            end
            later(details,0.05)
        end
        local function pools()
            for _=1,6 do
                local name = names[fi]
                if not name then
                    for key in pairs(keys) do order[#order+1]=key end
                    table.sort(order)
                    if #order>0 then return index.load(later,details,keys) end
                    return details()
                end
                fi=fi+1
                if not pcall(function() discover_pool(cm:get_faction(name),keys,false) end) then incomplete=true end
            end
            later(pools,0.05)
        end
        local function begin()
            local f=env.faction()
            local all = flags()
            incomplete = not all
            for id in pairs(all or {}) do keys[id]={} end
            if not pcall(discover_pool,f,keys,true) then incomplete=true end
            if not pcall(function()
                local factions=cm:model():world():faction_list()
                for i=0,factions:num_items()-1 do
                    local other=factions:item_at(i)
                    if other and not other:is_null_interface() and other:name()~=f:name()
                        and not (other.is_dead and other:is_dead()) then names[#names+1]=other:name() end
                end
            end) then incomplete=true end
            pools()
        end
        later(begin,0.5)
    end
    function api.request(force)
        if cm:is_multiplayer() or not next(base) then return end
        -- With a verified catalog even turn and mission events stay cheap,
        -- unless a supplemental runtime unit is still tracked on this save.
        if not force and next(preloaded)
            and cm:get_saved_value(env.setting('mod_ror', 'tracked')) ~= true then return end
        scan(force)
    end
    function api.reset()
        initial, pending_choices = true, nil
        for i=#units,static_count+1,-1 do units[i]=nil end
        env.update_tabs()
        live, scanning, queued = {}, false, false
        state, registering = {}, nil
        groups=new_index()
        M.mod_flags,M.mod_candidates,M.mod_scan_warning,M.mod_scanning=0,0,false,false
    end

    -- Append at most one slot per campaign update. Resolve a fresh group
    -- against the live unit, then let the engine confirm creation by key.
    local source, limit = 'wh3pt_mod_stock', 9999
    local function selected(key)
        return M.native_enabled and M.native_selected[key] == true
    end
    local function manage(def, value)
        if def.managed ~= value then
            cm:set_saved_value(env.setting('mod_ror_managed',def.id),value)
            def.managed = value
        end
        if value then set_tracked(true) end
    end
    -- A known group remains native even when its UI is closed or the engine
    -- refuses a stock change. Only unresolved units may use the paid fallback.
    local function resolve_group(f,def,st)
        if not st.resolved then
            st.route=groups.match(def.id,f)
            st.resolved=true
            if st.route and st.route.missing_source then
                M.mod_scan_warning=true
            elseif st.route and not st.route.unconfirmed then
                st.native=true
                st.custom=st.route.source~='wh3_main_regiments_of_renown_pool'
            end
        end
        def.custom=st.custom
        return st.route
    end
    local function register(f, entries)
        if registering then
            local id = registering.id
            if not entries[id] and registering.checks < 4 then
                registering.checks = registering.checks + 1
                return true
            end
            if not entries[id] then
                state[id].failed = '游戏未登记招募组'
                env.trace('mod register rejected',id)
            end
            registering = nil
        end
        for i=static_count+1,#units do
            local def=units[i]
            local id=def.id
            local st=state[id]
            if not selected(id) then
                if st then
                    st.failed,st.unlocked,st.dynamic,st.pool_error=nil,nil,nil,nil
                    st.custom,st.resolved,st.route,st.native=nil,nil,nil,nil
                end
                def.dynamic,def.custom,def.pool_error,def.missing_source=nil,nil,nil,nil
            elseif not entries[id] and not (st and st.failed) and def.can_stock and api.valid(id) then
                st=st or {}
                state[id]=st
                local route=resolve_group(f,def,st)
                if not route then
                    st.failed='未配置招募组'
                    env.trace('mod no group',id)
                elseif route.missing_source then
                    st.failed='已找到招募组，招募来源未确认，请检查 Mod 清单后点「重扫」'
                    env.trace('mod source unknown',id,route.group)
                else
                    env.trace('mod register empty',id,route.group,route.source,route.unconfirmed and 'unconfirmed' or 'indexed')
                    local ok,err=pcall(function()
                        env.check_append(f)
                        cm:add_unit_to_faction_mercenary_pool(f,id,route.source,
                            0,0,0,0,f:name(),'','',false,route.group)
                    end)
                    if ok then
                        registering={id=id,checks=0}
                        return true
                    end
                    st.failed='游戏拒绝登记招募组'
                    env.trace('mod register failed',id,tostring(err))
                end
            end
        end
        return false
    end

    -- Campaign unit caps are distinct from the army-wide RoR effect and
    -- mercenary stock. Payloads are additive, so remember only our own grant.
    local function adjust_cap(f,id,st,wanted)
        local name=env.setting('mod_ror_cap',id)
        local grant=tonumber(cm:get_saved_value(name)) or 0
        local current=f:unit_cap(id)
        assert(type(current)=='number' and current>=-1,'不能读取兵种上限')
        if st.cap_request then
            local request=st.cap_request
            if current==request.before and request.checks<3 then
                request.checks=request.checks+1
                return true
            end
            st.cap_request=nil
            local delta=current-request.before
            if current~=-1 and ((request.change>0 and delta<request.change) or (request.change<0 and delta>request.change)) then
                -- A clamped or ignored adjustment must not start an infinite
                -- series of additive payloads. Undo at most the confirmed part.
                local applied=request.change>0 and math.max(0,delta) or math.min(0,delta)
                grant=request.previous+applied
                cm:set_saved_value(name,grant)
                st.cap_failed=request.wanted
            end
        end
        if st.cap_failed==wanted then error('游戏未确认兵种上限') end
        st.cap_failed=nil
        if current==-1 then return false end
        -- A mod can reset its caps on load. Never subtract an old grant from
        -- a smaller, freshly reset cap or stack another full grant each turn.
        if grant>current then grant=0; cm:set_saved_value(name,0) end
        local change=wanted and math.max(0,limit-current) or -grant
        if change==0 then return false end
        local payload=cm:create_payload()
        assert(payload:unit_capacity_adjustment(f,id,change),'游戏拒绝调整兵种上限')
        cm:apply_payload(payload,f)
        cm:set_saved_value(name,grant+change)
        st.cap_request={before=current,previous=grant,wanted=wanted,checks=0,change=change}
        env.trace('mod cap',id,current,change)
        return true
    end

    local function sync_one(f,def,entry,wanted)
        local id=def.id
        local st=state[id] or {}
        state[id]=st
        assert(api.valid(id),'兵种已不可用')
        if wanted then
            resolve_group(f,def,st)
            if entry then st.native=true end
        end
        if not entry and not wanted then
            if adjust_cap(f,id,st,false) then return true end
            manage(def,false)
            return false
        end
        assert(entry,st.failed or '未找到本方招募池位')
        assert(not entry.duplicate and entry.count>=0 and entry.max>=0,'池位重复或不可用')
        def.local_pool=true
        local unit=f:mercenary_pool():mercenary_pool_units():item_at(entry.index)
        assert(unit and unit:unit_record():key()==id,'招募池顺序变化')
        if wanted and unit.faction_restriction_key then
            local owner=unit:faction_restriction_key()
            assert(not owner or owner=='' or owner==f:name(),'池位仅供其他派系招募')
        end
        local bonus=unit:scripted_capacity_bonus_for_source(source)
        -- The source bonus and the displayed maximum can update on different
        -- ticks. Poll without repeating writes or undoing an in-flight grant.
        local request=st.capacity_request
        if request then
            local applied=bonus==request.goal and (not request.wanted or entry.max>=env.stock)
            if not applied and request.checks<3 then
                request.checks=request.checks+1
                return true
            end
            if not applied and wanted==request.wanted then
                if not wanted then st.capacity_request=nil end
                error('游戏未确认招募池容量')
            end
            st.capacity_request=nil
        end
        local goal=wanted and math.max(0,env.stock-entry.max+bonus) or 0
        if wanted then manage(def,true) end
        if goal~=bonus then
            cm:set_mercenary_pool_unit_scripted_capacity_bonus(unit,goal,source)
            st.capacity_request={goal=goal,wanted=wanted,checks=0}
            return true
        end
        if adjust_cap(f,id,st,wanted) then return true end
        if not wanted then
            manage(def,false)
            return false
        end
        -- Clear only the player's event restriction. Do not complete a mission
        -- or remove a global lock. Recheck after the mod's turn/load callbacks.
        if not st.unlocked or field(id,'IsRecruitmentDisabled')==true then
            cm:remove_event_restricted_unit_record_for_faction(id,f:name())
            env.trace('mod unlock',id,f:name())
            st.unlocked=true
        end
        if entry.count<env.stock then
            cm:add_units_to_faction_mercenary_pool(f:command_queue_index(),id,env.stock-entry.count)
        end
        return false
    end
    function api.stock(f,entries)
        if register(f,entries) then return nil,true end
        local expected,changed={keys={},errors={}},false
        local has_tracked = false
        for key,def in pairs(live) do
            local wanted=selected(key)
            if wanted and not entries[key] and state[key] and state[key].failed then
                expected.errors[key]=state[key].failed
                has_tracked = true
            elseif wanted or def.managed then
                local ok,result=pcall(sync_one,f,def,entries[key],wanted)
                if not ok then
                    expected.errors[key]=tostring(result):gsub('^.-:%d+:%s*','')
                    if not wanted then env.trace('mod rollback failed',key,tostring(result)) end
                elseif result then changed=true
                elseif wanted then expected.keys[key]=def.label end
                if wanted or def.managed or (tonumber(cm:get_saved_value(env.setting('mod_ror_cap',key))) or 0) > 0 then
                    has_tracked = true
                end
            end
        end
        if not changed and not next(expected.errors) then set_tracked(has_tracked) end
        return expected,changed
    end
    function api.verify(expected,entries,f)
        for key in pairs(expected.keys) do
            local entry=entries[key]
            local cap=f:unit_cap(key)
            if not entry or entry.duplicate or entry.count<env.stock or entry.max<env.stock then
                expected.errors[key]='库存未确认，请检查原 Mod 的招募池'
            elseif cap~=-1 and cap<limit then
                expected.errors[key]='兵种上限未确认'
            elseif field(key,'IsRecruitmentDisabled')==true then
                expected.errors[key]='仍有招募限制，请检查原 Mod 的特殊条件'
            else
                M.native_ready[key]=true
            end
        end
        -- Every row owns its result. Never take an unrelated error from pairs()
        -- as the result of the most recent click.
        local focus,missing=expected.focus,nil
        for i=static_count+1,#units do
            local def=units[i]
            local key=def.id
            local reason=expected.errors[key]
            local st=state[key]
            if st then
                if entries[key] or def.local_pool then st.native=true end
                local dynamic,problem
                if reason and selected(key) and api.valid(key) then
                    if st.native or (st.route and st.route.missing_source) then
                        problem=reason
                        M.native_ready[key]=nil
                        if st.pool_error~=problem then env.trace('mod native failed',key,problem) end
                    else
                        dynamic=reason
                        M.native_ready[key]=true
                        if st.dynamic~=dynamic then env.trace('mod dynamic',key,dynamic) end
                    end
                end
                st.dynamic,st.pool_error=dynamic,problem
                def.dynamic,def.pool_error=dynamic,problem
                def.missing_source=problem and st.route and st.route.missing_source and not st.native
                if def.missing_source then missing=missing or def end
            end
        end
        if focus then
            local def=live[focus]
            if not def then error('本次选择的 Mod 兵种已不可用') end
            if def.missing_source then return def.label..' · '..def.pool_error end
            if def.dynamic and def.price_hint then return def.label..' · '..def.price_hint end
            if def.dynamic then return def.label..' · '..def.dynamic..'，已转入「动态招募」' end
            if expected.errors[focus] then error(def.label..' · '..expected.errors[focus]) end
            if not selected(focus) then return def.label..' 已移出招募池' end
            return def.label..(def.custom and ' 已加入原 Mod 专属招募池' or ' 已加入招募池')
        elseif missing then
            return missing.label..' · '..missing.pool_error
        elseif not M.native_enabled and next(expected.errors) then
            error('部分 Mod 加成未确认撤销，请查看精英日志')
        end
    end
    function api.dynamic_list()
        local result={}
        if M.native_enabled then
            for i=static_count+1,#units do
                local def=units[i]
                if selected(def.id) and def.dynamic then result[#result+1]=def end
            end
        end
        return result
    end
    local function army(cqi)
        local ch = cqi and cm:get_character_by_cqi(cqi)
        assert(ch and not ch:is_null_interface() and ch:faction():name()==env.faction():name()
            and ch:character_type('general') and not ch:is_wounded() and ch:has_military_force(),
            '请先选中我方在役领主')
        local force=ch:military_force()
        assert(force and not force:is_null_interface() and not force:is_armed_citizenry(),'请选择领主军队')
        return force
    end
    local function count(force,id)
        local list,n=force:unit_list(),0
        for i=0,list:num_items()-1 do
            if list:item_at(i):unit_key()==id then n=n+1 end
        end
        return n,list:num_items()
    end
    -- A rescan can reorder rows between mouse-down and mouse-up. Resolve
    -- actions by the original record key, never by a recycled row number.
    function api.index(key)
        local def=preloaded[key] or live[key]
        assert(def and units[def.index]==def,'该 Mod 兵种当前不可用')
        return def.index
    end
    function api.purchase(id)
        local def=units[api.index(id)]
        assert(api.valid(def.id),'该 Mod 兵种当前不可用')
        assert(not M.busy,'请等待上一次操作完成')
        assert(not cm:is_multiplayer() and not env.prebattle(),'战前或多人模式无法动态招募')
        assert(selected(id) and def.dynamic and not (state[id] and state[id].native),'该单位已移出动态招募')
        local price,hint=price_info(id)
        assert(not hint,hint)
        assert(not def.price_hint and price==def.recruitment_cost,'招募费用已变化，请点「重扫」')
        local buyer=env.faction()
        local balance=buyer:treasury()
        assert(balance>=price,'国库不足，需要 '..price..' 金')
        local cqi, key = M.selected_cqi, def.id
        local force=army(cqi)
        local before,total=count(force,key)
        assert(total<20,'所选军队已满')
        assert(cm.create_payload and cm.apply_payload,'当前游戏无法动态招募')
        local payload=cm:create_payload()
        assert(payload:add_unit(force,key,1,0,true),'游戏拒绝招募该兵种')
        -- Build both effects before submitting one payload. A rejected unit or
        -- debit cannot send the other half. Never retry a purchase automatically.
        assert(payload:treasury_adjustment(-price),'游戏拒绝扣除招募费')
        M.dynamic_message='正在招募 '..def.label
        M.busy=true
        local ok,err=pcall(function() cm:apply_payload(payload,buyer) end)
        if not ok then M.busy=false; error(err) end
        local checks=0
        local function confirm()
            local retry = false
            local ok_c, err_c = pcall(function()
                local valid,after=pcall(function() return count(army(cqi),key) end)
                local added=valid and after>before
                local ok_t, now_treasury = pcall(function() return env.faction():treasury() end)
                local charged=ok_t and now_treasury<=balance-price
                if (not added or not charged) and checks<3 then
                    checks=checks+1
                    retry = true
                    env.callback(confirm,0.15)
                    return
                end
                M.busy=false
                local text
                if added and charged then
                    text='已招募 '..def.label..' · 花费 '..price..' 金'
                elseif not added and charged and valid and ok_t and now_treasury==balance-price then
                    cm:treasury_mod(env.faction():name(),price)
                    text='未确认新增部队，已退回 '..price..' 金'
                else text='招募结果未确认，请核对军队和国库' end
                env.trace('mod purchase',key,cqi,price,added,charged)
                M.dynamic_message=text
                env.message(text,not (added and charged))
                env.guard(env.redraw)
            end)
            if not retry then
                M.busy = false
                if not ok_c then
                    env.trace('mod recruit confirm error', key, tostring(err_c))
                    pcall(env.message, '招募回读异常，请核对军队和国库', true)
                end
                pcall(env.refresh)
            end
        end
        env.callback(confirm,0.25)
    end
    return api
end
