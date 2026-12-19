-- Campaign town/province, army/character deep ops, and diplomacy interventions with model read-back.
local function create_campaign_ops(env)
    local api, pending, generation = {}, false, 0
    local respec_cqi
    function api.respeccing(cqi) return respec_cqi ~= nil and respec_cqi == cqi end
    local selected_region, selected_foreign_faction = nil, nil
    local bad_traits = (env.traits and env.traits.negative) or {}
    local trace = env.journal and env.journal('wh3pt_ops.log', 512 * 1024)
    local function note(text)
        (ModLog or out)('[WH3PT ops] ' .. text)
        if trace then trace(text) end
    end

    local function set_busy(flag)
        pending = flag
        if env.set_busy then env.set_busy(flag) end
    end

    local function lookup_str(cqi)
        return cm.char_lookup_str and cm:char_lookup_str(cqi) or ('character_cqi:' .. tostring(cqi))
    end

    local function ask_char(cqi, expression)
        if type(common) ~= 'table' or type(common.get_context_value) ~= 'function' then return nil end
        local ok, value = pcall(common.get_context_value, 'CcoCampaignCharacter', cqi, expression)
        if ok then return value end
        return nil
    end

    local function loc_string(key, fallback)
        if common and common.get_localised_string and type(key) == 'string' and key ~= '' then
            local ok, s = pcall(common.get_localised_string, key)
            if ok and type(s) == 'string' and s ~= '' then return s end
        end
        return fallback or key or ''
    end

    local function region_label(rkey)
        return loc_string('regions_onscreen_' .. tostring(rkey), rkey)
    end

    local function faction_label(fkey)
        return loc_string('factions_screen_name_' .. tostring(fkey), fkey)
    end

    local function is_rebel_faction(f)
        if not f or (f.is_null_interface and f:is_null_interface()) then return true end
        local name = f:name()
        if name == 'rebels' or (f.is_rebels and f:is_rebels()) then return true end
        return false
    end

    local function extract_region_from_event(c)
        if c and c.garrison_residence then
            local gr = c:garrison_residence()
            local reg = gr and (not gr.is_null_interface or not gr:is_null_interface()) and gr.region and gr:region()
            if reg and (not reg.is_null_interface or not reg:is_null_interface()) then return reg end
        end
        if c and c.settlement then
            local st = c:settlement()
            local reg = st and (not st.is_null_interface or not st:is_null_interface()) and st.region and st:region()
            if reg and (not reg.is_null_interface or not reg:is_null_interface()) then return reg end
        end
        if c and c.region then
            local reg = c:region()
            if reg and (not reg.is_null_interface or not reg:is_null_interface()) then return reg end
        end
        return nil
    end

    local function diplomacy_ui_faction(player_name)
        if type(find_uicomponent) ~= 'function' then return nil end
        local ok, key = pcall(function()
            local dd = find_uicomponent(core:get_ui_root(), 'diplomacy_dropdown')
            if not dd or not dd:Visible(true) then return nil end
            local budget = 2000
            local function walk(u, depth)
                if depth > 14 or budget <= 0 then return nil end
                budget = budget - 1
                if u.CurrentState and string.find(tostring(u:CurrentState()), 'selected', 1) then
                    local ok_c, ctx = pcall(function() return u:GetContextObject('CcoCampaignFaction') end)
                    if ok_c and ctx and ctx.Call then
                        local k = ctx:Call('FactionKey')
                        if type(k) == 'string' and k ~= '' and k ~= player_name then return k end
                    end
                end
                for i = 0, u:ChildCount() - 1 do
                    local found = walk(UIComponent(u:Find(i)), depth + 1)
                    if found then return found end
                end
                return nil
            end
            return walk(dd, 0)
        end)
        return ok and key or nil
    end

    local function require_turn()
        assert(not pending, '请等待上次操作回读完成')
        local f = env.faction()
        assert(cm:is_local_players_turn(true), '请在己方回合执行此操作')
        return f, f:name()
    end

    local function require_region()
        assert(type(selected_region) == 'string' and selected_region ~= '', '请先在战略地图上点击目标城镇或废墟')
        assert(cm.get_region, '当前战役环境不支持区域查询接口')
        local reg = cm:get_region(selected_region)
        assert(reg and (not reg.is_null_interface or not reg:is_null_interface()), '目标城镇区域不可用，请重新点选')
        return reg
    end

    local function require_own_region(fname)
        local reg = require_region()
        local abandoned = reg.is_abandoned and reg:is_abandoned() or false
        local owner = not abandoned and reg.owning_faction and reg:owning_faction()
        assert(not abandoned and owner and not owner:is_null_interface() and owner:name() == fname,
            '请先选中我方占领的城镇')
        return reg
    end

    local function require_active_character(fname)
        local ch = env.character and env.character()
        assert(ch and (not ch.is_null_interface or not ch:is_null_interface())
            and ch.faction and not ch:faction():is_null_interface() and ch:faction():name() == fname,
            '请先选中我方在役领主或英雄')
        assert(not (ch.is_wounded and ch:is_wounded()), '请先选中我方在役领主或英雄')
        local garrison = ch.has_military_force and ch:has_military_force()
            and ch:military_force() and ch:military_force().is_armed_citizenry and ch:military_force():is_armed_citizenry()
        assert(not garrison, '请选择领主或英雄，不是城镇驻军')
        return ch
    end

    local function require_foreign_faction(fname)
        local ui_key = diplomacy_ui_faction(fname)
        if ui_key then selected_foreign_faction = ui_key end
        assert(type(selected_foreign_faction) == 'string' and selected_foreign_faction ~= ''
            and selected_foreign_faction ~= fname,
            '请先点击地图上的目标派系城镇/军队，或在外交界面选中目标派系')
        local tf = cm:get_faction(selected_foreign_faction)
        assert(tf and (not tf.is_null_interface or not tf:is_null_interface()), '无法读取目标派系接口')
        assert(not (tf.is_dead and tf:is_dead()), '目标派系已灭亡，请重新选择其他派系')
        assert(not is_rebel_faction(tf), '叛军势力不支持外交协议操作')
        assert(not (tf.is_quest_battle_faction and tf:is_quest_battle_faction()), '任务战斗临时势力不支持外交协议操作')
        return tf, tf:name()
    end

    local function defer_readback(fn)
        local token = generation
        set_busy(true)
        env.callback(function()
            if token ~= generation then return end
            set_busy(false)
            env.guard(fn)
            env.render()
        end, 0.1)
    end

    function api.reset()
        selected_region, selected_foreign_faction = nil, nil
        respec_cqi = nil
        generation = generation + 1
        set_busy(false)
    end

    function api.selected_region() return selected_region end
    function api.selected_faction() return selected_foreign_faction end

    function api.summary()
        local parts = {}
        if selected_region then
            parts[#parts + 1] = '城镇：' .. region_label(selected_region)
        end
        local ok_f, pf = pcall(env.faction)
        local ui_key = ok_f and pf and diplomacy_ui_faction(pf:name()) or nil
        local foreign = ui_key or selected_foreign_faction
        if foreign then
            local ok, tf = pcall(function() return cm:get_faction(foreign) end)
            if ok and tf and (not tf.is_null_interface or not tf:is_null_interface())
                and not (tf.is_dead and tf:is_dead()) then
                parts[#parts + 1] = '外交：' .. faction_label(foreign)
            end
        end
        return #parts > 0 and table.concat(parts, ' · ') or nil
    end

    -- -----------------------------------------------------------------------
    -- Town & Province Toolbox
    -- -----------------------------------------------------------------------
    local function primary_building(reg)
        local st = reg.settlement and reg:settlement()
        assert(st and (not st.is_null_interface or not st:is_null_interface()), '无法读取当前城镇建筑槽接口')
        local slot = st.primary_slot and st:primary_slot()
        assert(slot and (not slot.is_null_interface or not slot:is_null_interface())
            and slot:has_building(), '无法读取城镇主建筑')
        return st, slot, slot:building()
    end

    function api.settlement_level(level)
        assert(type(level) == 'number' and level >= 1 and level <= 5 and level % 1 == 0, '主城等级须为 1～5 的整数')
        local _, fname = require_turn()
        local reg = require_own_region(fname)
        assert(cm.instantly_set_settlement_primary_slot_level, '当前战役环境不支持城镇主槽秒升接口')
        local st, _, building = primary_building(reg)
        local before = building:building_level()
        local chain = building.chain and building:chain()
        local route = env.town_tiers and env.town_tiers[chain]
        if route then
            assert(route[before] == building:name(), '当前主建筑与游戏数据不匹配')
            assert(not env.permits or env.permits(route[level]), '请先在安装器勾选并安装「小城升至五级」')
        end
        local rkey = reg:name()
        local rname = region_label(rkey)
        note('settlement_level ' .. rkey .. ': ' .. tostring(before) .. ' -> ' .. tostring(level))
        -- Some campaigns clamp the level setter. Only walk verified, adjacent
        -- upgrades of the original chain, re-acquiring the slot after each step.
        local function check_level(expected)
            local reg_now = cm:get_region(rkey)
            local owner = reg_now and not reg_now:is_null_interface() and not reg_now:is_abandoned()
                and reg_now:owning_faction()
            assert(owner and not owner:is_null_interface() and owner:name() == fname, '目标城镇归属已改变，升级中止')
            local st_now, slot, current = primary_building(reg_now)
            local after = current:building_level()
            note('settlement_level readback ' .. rkey .. ': ' .. tostring(after))
            if route then
                assert(route[after] == current:name(), '城镇主建筑已改变，升级中止')
                if after >= expected and after < level and cm.instantly_upgrade_building_in_region then
                    assert(cm:is_local_players_turn(true), '己方回合已结束，升级中止')
                    local key = route[after + 1]
                    assert(not env.permits or env.permits(key), '小城五级已关闭，升级中止')
                    note('settlement_level upgrade ' .. rkey .. ' -> ' .. key)
                    cm:instantly_upgrade_building_in_region(slot, key)
                    defer_readback(function() check_level(after + 1) end)
                    return
                end
            end
            if after == level then
                env.message('已将 ' .. rname .. ' 主城设为 ' .. tostring(after) .. ' 级')
            elseif env.skipped_towns and env.skipped_towns[chain] then
                env.message(rname .. ' 升级路线不兼容，保留游戏原有规则，当前 ' .. tostring(after) .. ' 级')
            elseif not (env.town_tiers_enabled and env.town_tiers_enabled()
                    or (env.town_tiers_enabled == nil and env.town_tiers))
                and after < level and after >= before
                and ((reg_now.is_province_capital and not reg_now:is_province_capital())
                    or (st_now.is_province_capital and not st_now:is_province_capital())) then
                local result = after > before and ' 主城升至当前上限 ' or ' 主城仍为 '
                env.message(rname .. result .. tostring(after) .. ' 级，可在安装器勾选并安装「小城升至五级」')
            else
                error('城镇主城等级未生效（当前 ' .. tostring(after) .. ' 级，目标 ' .. tostring(level) .. ' 级）')
            end
        end
        cm:instantly_set_settlement_primary_slot_level(st, level)
        defer_readback(function() check_level(before) end)
    end

    function api.province_growth_add(pts)
        assert(type(pts) == 'number' and pts >= 1 and pts <= 50 and pts % 1 == 0, '发展点数须为 1～50 的整数')
        local _, fname = require_turn()
        local reg = require_own_region(fname)
        assert(cm.add_development_points_to_region, '当前战役环境不支持行省发展点数接口')
        local rkey = reg:name()
        local rname = region_label(rkey)
        note('province_growth_add ' .. rkey .. ' +' .. tostring(pts))
        cm:add_development_points_to_region(rkey, pts)
        defer_readback(function()
            local reg_now = cm:get_region(rkey)
            assert(reg_now and not reg_now:is_null_interface()
                and reg_now:owning_faction() and reg_now:owning_faction():name() == fname,
                '目标城镇归属已改变，发展点数回读中止')
            env.message('已向 ' .. rname .. ' 所在行省注入 +' .. tostring(pts) .. ' 点人口发展点数')
        end)
    end

    function api.province_purify()
        local _, fname = require_turn()
        local reg = require_own_region(fname)
        assert(cm.change_corruption_in_province_by, '当前战役环境不支持行省腐蚀净化接口')
        local rkey = reg:name()
        local rname = region_label(rkey)
        local prov_name = reg.province_name and reg:province_name() or ''
        assert(prov_name ~= '', '无法读取目标城镇所属行省名称')
        local before = cm.get_total_corruption_value_in_region and cm:get_total_corruption_value_in_region(reg) or nil
        if type(before) == 'number' and before <= 0 then
            env.message(rname .. ' 所在行省当前没有任何腐蚀')
            return
        end
        note('province_purify ' .. prov_name .. ' (before=' .. tostring(before) .. ')')
        -- CA treats nil as uncorrupted: positive values reduce the other corruption types.
        cm:change_corruption_in_province_by(prov_name, nil, 100, 'post_battle_corruption_swing')
        defer_readback(function()
            local reg_now = cm:get_region(rkey)
            local after = (reg_now and cm.get_total_corruption_value_in_region)
                and cm:get_total_corruption_value_in_region(reg_now) or nil
            note('province_purify readback ' .. prov_name .. ': ' .. tostring(after))
            if type(before) == 'number' and type(after) == 'number' and after >= before and before > 0 then
                error('行省腐蚀净化未生效（当前总腐蚀 ' .. tostring(after) .. '）')
            end
            env.message('已净化 ' .. rname .. ' 所在行省全部腐蚀' .. (type(after) == 'number' and ('（剩余 ' .. tostring(after) .. '）') or ''))
        end)
    end

    function api.region_transfer()
        local _, fname = require_turn()
        local reg = require_region()
        assert(cm.transfer_region_to_faction, '当前战役环境不支持城镇接管接口')
        local abandoned = reg.is_abandoned and reg:is_abandoned() or false
        local owner = not abandoned and reg.owning_faction and reg:owning_faction()
        if not abandoned and owner and not owner:is_null_interface() and owner:name() == fname then
            error('该城镇已归属我方，无需重复接管')
        end
        local rkey = reg:name()
        local rname = region_label(rkey)
        note('region_transfer ' .. rkey .. ' -> ' .. fname .. (abandoned and ' (ruin)' or ''))
        cm:transfer_region_to_faction(rkey, fname)
        defer_readback(function()
            local reg_now = cm:get_region(rkey)
            local now_abandoned = reg_now and reg_now.is_abandoned and reg_now:is_abandoned() or false
            local now_owner = (reg_now and not now_abandoned and reg_now.owning_faction) and reg_now:owning_faction() or nil
            local ok_own = now_owner and not now_owner:is_null_interface() and now_owner:name() == fname
            note('region_transfer readback ' .. rkey .. ': owner=' .. tostring(ok_own and fname or 'other'))
            assert(ok_own, '接管城镇未生效：' .. rname)
            env.message((abandoned and '已定居废墟并接管：' or '已无损接管城镇：') .. rname)
        end)
    end

    -- -----------------------------------------------------------------------
    -- Army & Character Deep Operations
    -- -----------------------------------------------------------------------
    function api.heal_army()
        local _, fname = require_turn()
        local ch = require_active_character(fname)
        assert(ch.has_military_force and ch:has_military_force(), '请先选中我方在役军队')
        local force = ch:military_force()
        assert(force and not force:is_null_interface() and not force:is_armed_citizenry(), '请选择领主军队，不是城镇驻军')
        assert(cm.set_unit_hp_to_unary_of_maximum, '当前战役环境不支持部队兵力回满接口')
        local ulist = force:unit_list()
        assert(ulist and ulist:num_items() > 0, '当前军队没有可恢复的部队')
        local units = {}
        for i = 0, ulist:num_items() - 1 do
            local u = ulist:item_at(i)
            if u and (not u.is_null_interface or not u:is_null_interface()) then
                units[#units + 1] = u
                cm:set_unit_hp_to_unary_of_maximum(u, 1)
            end
        end
        assert(#units > 0, '当前军队没有可恢复的部队')
        local expected_count = #units
        local fallback_units = (not cm.get_character_by_cqi) and units or nil
        units = nil
        local cqi = ch.cqi and ch:cqi() or nil
        note('heal_army cqi=' .. tostring(cqi) .. ' units=' .. tostring(expected_count))
        defer_readback(function()
            local check_units = fallback_units or {}
            if cqi and cm.get_character_by_cqi then
                local ch_now = cm:get_character_by_cqi(cqi)
                if ch_now and (not ch_now.is_null_interface or not ch_now:is_null_interface())
                    and ch_now.has_military_force and ch_now:has_military_force() then
                    local mf = ch_now:military_force()
                    local ul = mf and (not mf.is_null_interface or not mf:is_null_interface()) and mf.unit_list and mf:unit_list() or nil
                    if ul and ul.num_items then
                        local fresh = {}
                        for i = 0, ul:num_items() - 1 do
                            local u = ul:item_at(i)
                            if u and (not u.is_null_interface or not u:is_null_interface()) then fresh[#fresh + 1] = u end
                        end
                        check_units = fresh
                    end
                end
            end
            local healed = 0
            for _, u in ipairs(check_units) do
                local ok, pct = pcall(function()
                    if u.is_null_interface and u:is_null_interface() then return 0 end
                    if u.percentage_proportion_of_full_strength then
                        return u:percentage_proportion_of_full_strength()
                    end
                    return 100
                end)
                if ok and type(pct) == 'number' and pct >= 99 then healed = healed + 1 end
            end
            note('heal_army readback: ' .. tostring(healed) .. '/' .. tostring(expected_count))
            assert(healed == expected_count, '全军满血恢复未完全生效（' .. tostring(healed) .. '/' .. tostring(expected_count) .. ' 队满编）')
            env.message('已将选中军队全部 ' .. tostring(healed) .. ' 支兵牌恢复至满血满编')
        end)
    end

    function api.revive_wounded()
        local f, fname = require_turn()
        assert(cm.stop_character_convalescing, '当前战役环境不支持伤兵立即苏醒接口')
        local clist = f.character_list and f:character_list()
        assert(clist and clist.num_items, '无法读取当前势力角色列表')
        local targets = {}
        for i = 0, clist:num_items() - 1 do
            local ch = clist:item_at(i)
            if ch and (not ch.is_null_interface or not ch:is_null_interface())
                and ch.is_wounded and ch:is_wounded() and ch.cqi then
                local cqi = ch:cqi()
                targets[#targets + 1] = cqi
                cm:stop_character_convalescing(cqi)
            end
        end
        if #targets == 0 then
            env.message('当前势力没有处于养伤冷却中的领主或英雄')
            return
        end
        note('revive_wounded ' .. fname .. ' count=' .. tostring(#targets))
        defer_readback(function()
            local revived = 0
            for _, cqi in ipairs(targets) do
                local ch = cm.get_character_by_cqi and cm:get_character_by_cqi(cqi) or nil
                if ch and (not ch.is_null_interface or not ch:is_null_interface())
                    and not (ch.is_wounded and ch:is_wounded()) then
                    revived = revived + 1
                end
            end
            note('revive_wounded readback: ' .. tostring(revived) .. '/' .. tostring(#targets))
            assert(revived > 0, '角色苏醒未生效')
            env.message('已立即唤醒 ' .. tostring(revived) .. ' 名养伤中的领主与英雄')
        end)
    end

    -- The list can be reordered by a reset. Match by skill key and reject
    -- missing or ambiguous data instead of counting unreadable levels as zero.
    local function respec_snapshot(cqi)
        local count, points = ask_char(cqi, 'SkillList.Size'), ask_char(cqi, 'SkillPointsAvailable')
        if type(count) ~= 'number' or count < 1 or count % 1 ~= 0 or type(points) ~= 'number'
            or points < 0 or points % 1 ~= 0 or ask_char(cqi, 'HasUncommitedSkills') ~= false then return end
        local tree = {count=count, points=points, levels={}, occurrences={}, learned={}, total=0}
        for i = 0, count - 1 do
            local path = 'SkillList.At(' .. i .. ')'
            local bg = ask_char(cqi, path .. '.IsBackgroundSkill')
            if type(bg) ~= 'boolean' then return end
            if not bg then
                local key, level = ask_char(cqi, path .. '.Key'), ask_char(cqi, path .. '.Level')
                if type(key) ~= 'string' or key == '' or (tree.levels[key] ~= nil and tree.levels[key] ~= level)
                    or type(level) ~= 'number' or level < 0 or level % 1 ~= 0 then return end
                tree.levels[key] = level
                tree.occurrences[key] = (tree.occurrences[key] or 0) + 1
                if level > 0 and tree.occurrences[key] == 1 then
                    local indent = tonumber(ask_char(cqi, path .. '.Indent')) or 0
                    tree.learned[#tree.learned+1] = {key=key, level=level, indent=indent}
                    tree.total = tree.total + level
                end
            end
        end
        return tree
    end

    function api.respec_skills()
        local _, fname = require_turn()
        local ch = require_active_character(fname)
        assert(cm.remove_skill_point, '当前战役环境不支持技能点重置接口')
        local cqi = ch:cqi()
        assert(ask_char(cqi, 'IsPlayerCharacter') ~= false, '只能重置当前玩家角色的技能点')
        assert(ask_char(cqi, 'HasUncommitedSkills') ~= true, '请先确认或取消原生界面中尚未提交的技能选择')
        local before = assert(respec_snapshot(cqi), '无法完整读取技能树和可用点数，已取消洗点')
        if before.total == 0 then
            env.message('选中角色当前没有已投入的非背景技能点')
            return
        end
        table.sort(before.learned, function(a, b)
            if a.indent ~= b.indent then return a.indent > b.indent end
            return a.key < b.key
        end)
        local lookup = lookup_str(cqi)
        note('respec_skills cqi=' .. cqi .. ' nodes=' .. #before.learned .. ' points=' .. before.total)
        respec_cqi = cqi
        for _, s in ipairs(before.learned) do
            for _ = 1, s.level do
                local ok, result = pcall(cm.remove_skill_point, cm, lookup, s.key, true)
                if not ok or result == false then
                    note('respec_skills rejected ' .. s.key .. ': ' .. tostring(result))
                    break
                end
            end
        end
        defer_readback(function()
            respec_cqi = nil
            local ch_now = cm:get_character_by_cqi(cqi)
            assert(ch_now and not ch_now:is_null_interface() and ch_now:faction():name() == fname, '目标角色已失效')
            local unknown = '洗点结果未确认，请核对技能等级和可用点数'
            local after = assert(respec_snapshot(cqi), unknown)
            assert(before.count == after.count, unknown)
            local removed = 0
            for key, level in pairs(before.levels) do
                local now = after.levels[key]
                assert(now ~= nil and now <= level and before.occurrences[key] == after.occurrences[key], unknown)
                removed = removed + level - now
            end
            for key in pairs(after.levels) do assert(before.levels[key] ~= nil, unknown) end
            local refunded = after.points - before.points
            note('respec_skills readback cqi=' .. cqi .. ': removed=' .. removed .. ' refunded=' .. refunded)
            assert(removed == refunded, unknown)
            assert(refunded > 0, '技能点洗点未生效（角色可能仅拥有不可移除的初始固有技能）')
            local partial = removed < before.total
            local text = partial and '部分技能未重置，确认退还 ' or '已重置选中角色技能，退还 '
            env.message(text .. refunded .. ' 点（当前可用 ' .. after.points .. ' 点）', partial)
        end)
    end

    function api.clean_traits()
        local _, fname = require_turn()
        local ch = require_active_character(fname)
        assert(cm.force_remove_trait, '当前战役环境不支持特性移除接口')
        local cqi = ch:cqi()
        local lookup = lookup_str(cqi)
        local found, seen = {}, {}
        local raw_list = nil
        if ch.all_traits then
            raw_list = ch:all_traits()
        elseif ch.character_details and ch:character_details() and ch:character_details().all_traits then
            raw_list = ch:character_details():all_traits()
        end
        if type(raw_list) == 'table' then
            for i = 1, #raw_list do
                local tkey = raw_list[i]
                if bad_traits[tkey] and not seen[tkey] then
                    seen[tkey] = true
                    found[#found + 1] = tkey
                end
            end
        elseif ch.has_trait then
            for tkey in pairs(bad_traits) do
                if ch:has_trait(tkey) then
                    found[#found + 1] = tkey
                end
            end
        else
            error('当前角色接口不支持读取特性列表')
        end
        if #found == 0 then
            env.message('选中角色当前没有任何已知负面特性')
            return
        end
        table.sort(found)
        note('clean_traits cqi=' .. tostring(cqi) .. ' traits=' .. table.concat(found, ','))
        for _, tkey in ipairs(found) do
            cm:force_remove_trait(lookup, tkey)
        end
        defer_readback(function()
            local ch_now = (cqi and cm.get_character_by_cqi and cm:get_character_by_cqi(cqi)) or ch
            assert(ch_now and not ch_now:is_null_interface() and ch_now:faction():name() == fname, '目标角色已失效')
            local after_set = {}
            if ch_now.all_traits then
                for _, t in ipairs(ch_now:all_traits() or {}) do after_set[t] = true end
            elseif ch_now.character_details and ch_now:character_details() and ch_now:character_details().all_traits then
                for _, t in ipairs(ch_now:character_details():all_traits() or {}) do after_set[t] = true end
            end
            local cleared = {}
            for _, tkey in ipairs(found) do
                local still = after_set[tkey] or (not ch_now.all_traits and ch_now.has_trait and ch_now:has_trait(tkey))
                if not still then
                    cleared[#cleared + 1] = bad_traits[tkey] or tkey
                end
            end
            note('clean_traits readback cqi=' .. tostring(cqi) .. ': removed=' .. tostring(#cleared) .. '/' .. tostring(#found))
            assert(#cleared > 0, '负面特性净化未生效')
            env.message('已净化 ' .. tostring(#cleared) .. ' 项负面特性：' .. table.concat(cleared, '、'))
        end)
    end

    -- -----------------------------------------------------------------------
    -- Quick Diplomacy Intervention
    -- -----------------------------------------------------------------------
    function api.diplo_peace()
        local f, fname = require_turn()
        local tf, tkey = require_foreign_faction(fname)
        assert(cm.force_make_peace, '当前战役环境不支持强制停战接口')
        local tname = faction_label(tkey)
        if f.at_war_with and not f:at_war_with(tf) then
            env.message('当前与 ' .. tname .. ' 并未处于战争状态')
            return
        end
        note('diplo_peace ' .. fname .. ' <-> ' .. tkey)
        cm:force_make_peace(fname, tkey)
        defer_readback(function()
            local f_now, tf_now = env.faction(), cm:get_faction(tkey)
            if f_now.at_war_with and tf_now and not tf_now:is_null_interface() then
                assert(not f_now:at_war_with(tf_now), '强制停战未生效：仍与 ' .. tname .. ' 处于战争状态')
            end
            env.message('已与 ' .. tname .. ' 强制缔结和平')
        end)
    end

    function api.diplo_trade()
        local f, fname = require_turn()
        local tf, tkey = require_foreign_faction(fname)
        assert(cm.force_make_trade_agreement, '当前战役环境不支持强制贸易接口')
        local tname = faction_label(tkey)
        if f.at_war_with and f:at_war_with(tf) then
            error('正与 ' .. tname .. ' 处于战争状态，请先执行强制停战')
        end
        if cm.faction_has_trade_agreement_with_faction and cm:faction_has_trade_agreement_with_faction(f, tf) then
            env.message('已与 ' .. tname .. ' 签有贸易协定')
            return
        end
        note('diplo_trade ' .. fname .. ' <-> ' .. tkey)
        cm:force_make_trade_agreement(fname, tkey)
        defer_readback(function()
            local f_now, tf_now = env.faction(), cm:get_faction(tkey)
            if cm.faction_has_trade_agreement_with_faction and tf_now and not tf_now:is_null_interface() then
                assert(cm:faction_has_trade_agreement_with_faction(f_now, tf_now),
                    '强制贸易协定未生效（部分派系机制本身不支持贸易）')
            end
            env.message('已与 ' .. tname .. ' 强制建立贸易协定')
        end)
    end

    local function master_of(f)
        if f.is_vassal and f:is_vassal() and f.master then
            local master = f:master()
            if master and not master:is_null_interface() then return master:name() end
        end
    end

    function api.diplo_vassal()
        local f, fname = require_turn()
        local tf, tkey = require_foreign_faction(fname)
        assert(cm.force_make_vassal, '当前战役环境不支持强制附庸接口')
        local tname = faction_label(tkey)
        local master = master_of(tf)
        if master == fname then
            env.message(tname .. ' 已经是我方的附庸势力')
            return
        end
        assert(master_of(f) ~= tkey, '请先解除我方与目标宗主的附庸关系')
        assert(not master, '请先解除目标与其现有宗主的附庸关系')
        note('diplo_vassal master=' .. fname .. ' vassal=' .. tkey)
        cm:force_make_vassal(fname, tkey)
        defer_readback(function()
            local tf_now = cm:get_faction(tkey)
            local ok_v = tf_now and not tf_now:is_null_interface() and tf_now.is_vassal and tf_now:is_vassal()
            if ok_v and tf_now.master and not tf_now:master():is_null_interface() then
                ok_v = tf_now:master():name() == fname
            end
            assert(ok_v, '强制纳为附庸未生效：' .. tname)
            env.message('已将 ' .. tname .. ' 强制纳为附庸')
        end)
    end

    function api.diplo_confed()
        local f, fname = require_turn()
        local tf, tkey = require_foreign_faction(fname)
        assert(cm.force_confederation, '当前战役环境不支持强制合邦接口')
        local tname = faction_label(tkey)
        local master = master_of(tf)
        assert(master_of(f) ~= tkey, '请先解除我方与目标宗主的附庸关系')
        assert(not master or master == fname, '请先解除目标与其现有宗主的附庸关系')
        if f.subculture and tf.subculture then
            local sc_a, sc_b = f:subculture(), tf:subculture()
            local grn = {wh_main_sc_grn_greenskins = true, wh_main_sc_grn_savage_orcs = true}
            if type(sc_a) == 'string' and sc_a ~= '' and type(sc_b) == 'string' and sc_b ~= ''
                and sc_a ~= sc_b and not (grn[sc_a] and grn[sc_b]) then
                error('仅支持合邦同文化种族派系（异族势力请使用「强制纳为附庸」或「接管城镇」）')
            end
        end
        note('diplo_confed absorbing=' .. fname .. ' target=' .. tkey)
        cm:force_confederation(fname, tkey)
        defer_readback(function()
            local tf_now = cm:get_faction(tkey)
            local dead = not tf_now or tf_now:is_null_interface() or (tf_now.is_dead and tf_now:is_dead())
            assert(dead, '强制合邦未生效：' .. tname)
            selected_foreign_faction = nil
            env.message('已成功强制合邦吞并：' .. tname)
        end)
    end

    -- -----------------------------------------------------------------------
    -- Campaign Selection Listeners
    -- -----------------------------------------------------------------------
    local sel_render = env.selection_render or env.render
    core:remove_listener('wh3pt_ops_settlement_select')
    core:add_listener('wh3pt_ops_settlement_select', 'SettlementSelected', true, function(c)
        if cm:is_multiplayer() then return end
        env.guard(function()
            local f = env.faction()
            local fname = f:name()
            local prev_reg, prev_for = selected_region, selected_foreign_faction
            local reg = extract_region_from_event(c)
            if reg then
                selected_region = reg:name()
                local abandoned = reg.is_abandoned and reg:is_abandoned() or false
                local owner = not abandoned and reg.owning_faction and reg:owning_faction()
                if owner and not owner:is_null_interface() and owner:name() ~= fname and not is_rebel_faction(owner) then
                    selected_foreign_faction = owner:name()
                end
            end
            if selected_region ~= prev_reg or selected_foreign_faction ~= prev_for or not reg then sel_render() end
        end)
    end, true)

    core:remove_listener('wh3pt_ops_settlement_deselect')
    core:add_listener('wh3pt_ops_settlement_deselect', 'SettlementDeselected', true, function()
        if cm:is_multiplayer() then return end
        if selected_region ~= nil then
            selected_region = nil
            sel_render()
        end
    end, true)

    core:remove_listener('wh3pt_ops_char_select')
    core:add_listener('wh3pt_ops_char_select', 'CharacterSelected', function(c)
        return c and c.character ~= nil
    end, function(c)
        if cm:is_multiplayer() then return end
        env.guard(function()
            local f = env.faction()
            local fname = f:name()
            local prev_reg, prev_for = selected_region, selected_foreign_faction
            selected_region = nil
            local ch = c:character()
            if ch and (not ch.is_null_interface or not ch:is_null_interface())
                and ch.faction and not ch:faction():is_null_interface() then
                local cf = ch:faction()
                if cf:name() ~= fname and not is_rebel_faction(cf) then
                    selected_foreign_faction = cf:name()
                end
            end
            if selected_region ~= prev_reg or selected_foreign_faction ~= prev_for then sel_render() end
        end)
    end, true)

    api.reset()
    return api
end
