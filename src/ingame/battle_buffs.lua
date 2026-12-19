-- A battle can change attributes directly, and suspend custom passives
-- brought in by the campaign. Never disable an original unit ability.
local function create_battle_buffs(manager, general, catalog, fit, help, report)
    local api, link = {}, buff_link(catalog)
    local available, selected, changed, disabled = {}, {}, {}, {}
    local has_passives, missing_read = false, false
    local linked, page, query, only, opened = false, 1, '', false, false
    local body, controls, slots, results = {}, {}, {}, {}
    local size = 7
    local function prepare(input)
        available = {}
        for _, d in ipairs(catalog) do
            if d.attr or (input and input[d.id]) then
                available[#available+1] = d
                if d.ability then has_passives = true end
            end
        end
    end
    prepare()
    function api.load()
        if #catalog == 0 then return end
        local input = link.read('wh3pt_buff_in_')
        if not input then return end
        linked, selected = true, input
        prepare(input)
    end

    -- Read this recipient's active phases, not the caster's readiness. A unit
    -- can own a dormant passive, or receive the phase without owning its source.
    local phases_expr = 'ActiveEffectList.JoinString(PhaseRecordContext.RecordKey, ",")'
    local sources_expr = 'ActiveEffectList.JoinString(AbilityContext.RecordKey, ",")'
    local function active_keys(id)
        if not common or not common.get_context_value then return end
        local function read(expr)
            local ok, value = pcall(common.get_context_value, 'CcoBattleUnit', tostring(id), expr)
            if ok then return value end
        end
        local function parse(text)
            if type(text) ~= 'string' or text == '' or text:match('[^%w_,%.%-]') then return end
            local keys, count = {}, 0
            for key in text:gmatch('[^,]+') do
                if not key:match('_') then return end
                keys[key] = true
                count = count + 1
            end
            if count > 0 then return keys end
        end
        local phases = parse(read(phases_expr))
        if phases then return phases end
        if read('ActiveEffectList.IsEmpty') == true then return {} end
        return nil, parse(read(sources_expr))
    end
    local function matches(keys, candidates)
        for _, key in ipairs(candidates or {}) do
            if keys[key] then return true end
        end
        return false
    end

    -- Track only writes we made. Native traits must survive deselection.
    local function sync(stopping, passives_only)
        local uncertain = false
        local armies, seen, failures = manager:get_player_alliance():armies(), {}, 0
        local function visit(u, id, player)
            local added, paused = changed[id] or {}, disabled[id] or {}
            changed[id], disabled[id] = added, paused
            local owned, phases, sources, active_abilities
            if has_passives and not stopping then
                owned = {}
                for _, key in pairs(u:owned_passive_special_abilities()) do owned[key] = true end
            end
            local checked = false
            for _, d in ipairs(available) do
                local want = player and selected[d.id] == true
                local key = d.attr or d.ability
                if d.attr and not passives_only and (want or added[key]) then
                    local v = u:has_attribute(key)
                    assert(type(v) == 'boolean')
                    if v ~= want then
                        if want then added[key] = true end
                        u:set_stat_attribute(key, want)
                        assert(u:has_attribute(key) == want)
                    end
                    if not want then added[key] = nil end
                elseif d.ability and owned then
                    if not owned[key] then
                        -- Transformation or a reinforcement without this passive.
                        paused[key] = nil
                    else
                        local pause = not want
                        if want then
                            if not checked then
                                phases, sources = active_keys(id)
                                checked = true
                            end
                            if phases then
                                pause = matches(phases, d.native_phases)
                            elseif sources and not matches(sources, d.native_multi) then
                                pause = matches(sources, d.native_single)
                            else
                                -- Retry on the next tick. Only the private copy
                                -- may be suspended, never the unit's original.
                                pause = matches(owned, d.native_self)
                                if d.mod_token then
                                    -- Equipment may grant an active ability or a multi-stage cast.
                                    -- Keep a confirmed duplicate paused during a context gap.
                                    if not active_abilities then
                                        active_abilities = {}
                                        local ok, list = pcall(function() return u:owned_non_passive_special_abilities() end)
                                        if ok and type(list) == 'table' then
                                            for _, name in pairs(list) do active_abilities[name] = true end
                                        end
                                    end
                                    pause = pause or paused[key] == 'native'
                                        or (sources and matches(sources, d.native_multi))
                                        or matches(owned, d.native_single) or matches(owned, d.native_multi)
                                        or matches(active_abilities, d.native_single) or matches(active_abilities, d.native_multi)
                                end
                                if pause then uncertain = true end
                            end
                        end
                        if (paused[key] ~= nil) ~= pause then
                            assert(key:match('^wh3pt_buff_'), '非法特殊 Buff 标识')
                            u:disable_special_ability(key, pause)
                        end
                        paused[key] = pause and (want and 'native' or 'off') or nil
                    end
                end
            end
            if not next(added) then changed[id] = nil end
            if not next(paused) then disabled[id] = nil end
        end
        for a = 1, armies:count() do
            local list = armies:item(a):units()
            for i = 1, list:count() do
                local u = list:item(i)
                local id = u:unique_ui_id()
                seen[id] = true
                local live = (not u.is_deployed or u:is_deployed()) and (not u.number_of_men_alive or u:number_of_men_alive() > 0)
                local player = live and (u:is_player_controlled() or (general.owns(u) and general.managed(id)))
                if player or changed[id] or disabled[id] then
                    if not pcall(visit, u, id, player) then failures = failures + 1 end
                end
            end
        end
        for _, records in ipairs({changed, disabled}) do
            for id in pairs(records) do if not seen[id] then records[id] = nil end end
        end
        if uncertain and not missing_read then
            report('无法读取部分原生效果，暂保留自带技能并重试', 'danger')
        end
        missing_read = uncertain
        return failures
    end
    local watch, last_failed = false, 0
    local function needs_sync()
        if has_passives or next(changed) or next(disabled) then return true end
        for _, d in ipairs(available) do
            if d.attr and selected[d.id] or d.ability and not selected[d.id] then return true end
        end
        return false
    end
    function api.tick(passives_only)
        if not watch and not needs_sync() then return end
        local failed = sync(false, passives_only)
        watch = needs_sync()
        if failed > 0 and failed ~= last_failed then report(failed .. ' 支部队未能同步特殊 Buff，正在重试','danger') end
        last_failed = failed
    end
    local function has_active_passives()
        if not has_passives then return false end
        if next(disabled) then return true end
        for _, d in ipairs(available) do
            if d.ability and selected[d.id] then return true end
        end
        return false
    end
    function api.fast_tick()
        if has_active_passives() then api.tick(true) end
    end
    function api.stop()
        -- The engine discards battle-only passives. Never re-enable a duplicate
        -- or a deselected copy during teardown.
        selected = {}
        if next(changed) then sync(true) end
    end
    local function toggle(d)
        local old = selected[d.id]
        selected[d.id] = not old
        local ok, err = pcall(function()
            assert(sync() == 0, '部分部队拒绝修改，已取消切换')
            if linked then
                core:svr_save_bool('wh3pt_buff_changed', false)
                link.write('wh3pt_buff_out_', selected)
                core:svr_save_bool('wh3pt_buff_changed', true)
            end
        end)
        if not ok then
            selected[d.id] = old
            pcall(sync)
            error(err)
        end
        watch = needs_sync()
        if missing_read then return report('已保存选择，原生效果读取异常时优先保留自带技能','danger') end
        report(d.label .. (selected[d.id] and ' · 开启' or ' · 关闭') .. (linked and ' · 返回战役后保存' or ' · 仅本场'))
    end
    local function draw()
        results = {}
        local count = 0
        for _, d in ipairs(available) do
            if selected[d.id] then count = count + 1 end
            if (not only or selected[d.id]) and buff_matches(d,query) then results[#results+1] = d end
        end
        local max_page = math.max(1, math.ceil(#results/size))
        page = math.max(1, math.min(max_page, page))
        fit(controls.filter, only and '已选' or '全部', only and 'enabled' or 'active')
        fit(controls.info, '已选 ' .. count .. ' · 匹配 ' .. #results .. ' · ' .. page .. '/' .. max_page, 'hint')
        for i = 1, size do
            local d = results[(page-1)*size+i]
            slots[i]:SetVisible(d ~= nil)
            if d then
                local on = selected[d.id]
                fit(slots[i], (on and '✓ ' or '□ ') .. d.group .. ' · ' .. d.label, on and 'enabled' or 'active')
                help(slots[i], d.label .. '\n' .. d.hint .. '\n' .. d.key ..
                    (d.mod and ('\n来源 Mod · '..d.mod) or '') ..
                    (d.ability and '\n原生效果生效时暂停补充，失效时自动补回。关闭不影响原技能。' or ''))
            end
        end
    end
    function api.ui(panel, make, normal)
        if #catalog == 0 then return end
        body = normal
        local function item(id, kind, x, y, w, text)
            local c = make(panel, 'buff_'..id, kind, x, y, w, 26, text, kind == 'label' and 'hint' or 'active', 12)
            controls[id] = c
            c:SetVisible(false)
            return c
        end
        item('query','input',14,46,162)
        item('search','button',180,46,56,'搜索')
        item('back','button',240,46,42,'返回')
        item('filter','button',286,46,68,'全部')
        for i = 1, size do slots[i] = item('row_'..i,'button',14,76+(i-1)*30,340,'') end
        item('info','label',14,285,200,'')
        item('prev','button',218,285,66,'上页')
        item('next','button',288,285,66,'下页')
        item('hint','label',14,310,340,'属性可直接切换，战技和治疗需在战役中预选')
        api.tab = make(panel,'buff_tab','button',266,229,88,20,'特殊 Buff','accent',12)
    end
    function api.click(action)
        if #catalog == 0 then return end
        if action == 'buff_tab' then
            opened = not opened
            for _, c in ipairs(body) do c:SetVisible(not opened) end
            for _, c in pairs(controls) do c:SetVisible(opened) end
            api.tab:SetVisible(not opened)
            if opened then
                draw()
            end
            return
        end
        if not opened then return end
        if action == 'buff_back' then return api.click('buff_tab')
        elseif action == 'buff_search' then query, page = controls.query:GetStateText() or '', 1
        elseif action == 'buff_filter' then only, page = not only, 1
        elseif action == 'buff_next' then page = page + 1
        elseif action == 'buff_prev' then page = page - 1
        else
            local i = tonumber(action:match('^buff_row_(%d+)$'))
            if i and i >= 1 and i <= size and results[(page-1)*size+i] then toggle(results[(page-1)*size+i]) end
        end
        draw()
    end
    return api
end

