-- Campaign army ranks and selected character skill points use live game interfaces.
local function create_target_actions(env)
    local pending, generation = false, 0
    local exclusive = env.data and env.data.exclusive or {}
    local trace = env.journal and env.journal('wh3pt_skills.log', 1024 * 1024)
    local function note(text) if trace then trace('skill_points: ' .. text) end end
    local function ask(cqi, expression)
        if type(common) ~= 'table' or type(common.get_context_value) ~= 'function' then return nil end
        local ok, value = pcall(common.get_context_value, 'CcoCampaignCharacter', cqi, expression)
        if ok then return value end
        return nil
    end
    local function selected_character()
        local f = env.faction()
        local ch = env.character and env.character()
        assert(ch and not ch:is_null_interface() and ch:faction():name() == f:name(), '请先选中我方在役领主或英雄')
        assert(not ch:is_wounded(), '请先选中我方在役领主或英雄')
        local garrison = ch:has_military_force() and ch:military_force():is_armed_citizenry()
        assert(not garrison, '请先选中我方在役领主或英雄')
        return ch, f:name()
    end
    local function army_units()
        local f = env.faction()
        local ch = env.character and env.character()
        assert(ch and not ch:is_null_interface() and ch:faction():name() == f:name(), '请先选中我方军队')
        assert(not ch:is_wounded() and ch:has_military_force(), '请先选中我方在役军队')
        local force = ch:military_force()
        assert(not force:is_armed_citizenry(), '请选择领主军队，不是城镇驻军')
        local units, targets = force:unit_list(), {}
        for i = 0, units:num_items() - 1 do
            local unit = units:item_at(i)
            -- Both commanders and embedded agents are character cards.
            local character = unit:associated_character()
            if not unit:has_unit_commander() and character:is_null_interface() then
                assert(unit:faction():name() == f:name(), '部队归属已改变，请重新选择军队')
                targets[#targets + 1] = unit
            end
        end
        assert(#targets > 0, '当前军队没有可修改的普通部队')
        return targets, f:name(), ch
    end
    local api = {}
    function api.reset()
        pending, generation = false, generation + 1
    end
    function api.summary()
        local ok, units = pcall(army_units)
        if not ok then return '请选中我方军队；领主和英雄不参与修改' end
        return '本军队 ' .. #units .. ' 队普通/精英部队；排除领主和英雄'
    end
    function api.rank(target)
        assert(not pending, '请等待上次操作回读')
        assert(type(target) == 'number' and target >= 0 and target <= 9 and target % 1 == 0, '部队等级须为 0～9 的整数')
        local units, owner, ch = army_units()
        local cqi = ch and ch.cqi and ch:cqi() or nil
        local errors = {}
        for _, unit in ipairs(units) do
            local ok, err = pcall(function()
                local before = unit:experience_level()
                if before ~= target then cm:add_experience_to_unit(unit, target - before) end
            end)
            if not ok then errors[#errors + 1] = tostring(err) end
        end
        local token = generation
        pending = true
        env.callback(function()
            if token ~= generation then return end
            pending = false
            env.guard(function()
                local check_units = units
                local ch_now = (cqi and cm.get_character_by_cqi and cm:get_character_by_cqi(cqi)) or nil
                if ch_now and not ch_now:is_null_interface() and ch_now.has_military_force and ch_now:has_military_force() then
                    local mf = ch_now:military_force()
                    if mf and (not mf.is_null_interface or not mf:is_null_interface()) and mf.unit_list then
                        local fresh, ul = {}, mf:unit_list()
                        for i = 0, ul:num_items() - 1 do
                            local u = ul:item_at(i)
                            local assoc = u:associated_character()
                            if not u:has_unit_commander() and assoc:is_null_interface() then
                                fresh[#fresh + 1] = u
                            end
                        end
                        check_units = fresh
                    end
                end
                local passed = 0
                for _, unit in ipairs(check_units) do
                    local ok, actual = pcall(function()
                        assert(not unit:is_null_interface() and unit:faction():name() == owner, '目标部队已失效')
                        return unit:experience_level()
                    end)
                    if ok and actual == target then passed = passed + 1 end
                end
                assert(passed == #units, '等级设置未全部生效：' .. passed .. '/' .. #units .. ' 队达到 ' .. target .. ' 级' .. (#errors > 0 and ('；' .. errors[1]) or ''))
                env.message('本军队 ' .. passed .. ' 队部队已设为 ' .. target .. ' 级；领主/英雄未修改')
            end)
            env.render()
        end, 0.1)
    end
    -- Adjusts the selected character's available skill points by temporarily stepping a
    -- skill node up and immediately removing that point (with or without refund), leaving
    -- all learned skill levels untouched while changing the underlying skill point pool.
    function api.skill_points(target)
        assert(not pending, '请等待上次操作回读')
        assert(type(target) == 'number' and target >= 0 and target <= 99 and target % 1 == 0, '技能点须为 0～99 的整数')
        local ch, owner = selected_character()
        local cqi = ch.cqi and ch:cqi()
        local lookup = cm.char_lookup_str and cm:char_lookup_str(cqi) or ('character_cqi:' .. tostring(cqi))
        assert(ask(cqi, 'IsPlayerCharacter') ~= false, '只能修改当前玩家角色的技能点')
        local uncommitted = ask(cqi, 'HasUncommitedSkills')
        assert(uncommitted == false, uncommitted == true and '请先确认或取消原生界面中尚未提交的技能选择' or '无法读取角色技能状态，请稍后重试')
        local before = ask(cqi, 'SkillPointsAvailable')
        assert(type(before) == 'number', '无法读取当前角色的技能点')
        local count = ask(cqi, 'SkillList.Size')
        assert(type(count) == 'number' and count > 0, '无法读取当前角色的技能树')
        local subtype = ch.character_subtype_key and ch:character_subtype_key() or ''
        local choices = exclusive[subtype] or {}
        local spendable = 0
        local inc_pref, inc_any, dec_pref, dec_any, learned_any, multi_any
        for i = 0, count - 1 do
            local path = 'SkillList.At(' .. i .. ')'
            if ask(cqi, path .. '.IsBackgroundSkill') == false then
                local status = ask(cqi, path .. '.Status')
                local key = ask(cqi, path .. '.Key')
                local level, total = ask(cqi, path .. '.Level'), ask(cqi, path .. '.TotalLevels')
                if type(key) == 'string' and key ~= '' and type(level) == 'number' and type(total) == 'number' then
                    if status == 'active' or status == 'inactive' then
                        spendable = spendable + math.max(0, total - level)
                    end
                    local item = {key = key, path = path, level = level, total = total, status = status}
                    if level < total then
                        if not inc_any then inc_any = item end
                        if not choices[key] and (not inc_pref or (inc_pref.status ~= 'active' and status == 'active')) then
                            inc_pref = item
                        end
                        if status == 'active' or level > 0 then
                            if not dec_any then dec_any = item end
                            if not choices[key] and not dec_pref then dec_pref = item end
                        elseif level == 0 and total >= 2 and not multi_any then
                            multi_any = item
                        end
                    elseif level > 0 and not learned_any then
                        learned_any = item
                    end
                end
            end
        end
        assert(target <= before or target <= spendable, spendable > 0
            and ('目标点数超出当前可分配技能上限（最多 ' .. tostring(spendable) .. ' 点）')
            or '当前角色没有可分配的未满级技能')
        local carrier
        local token = generation
        local function finish_readback()
            pending = false
            env.guard(function()
                local ch_now = (cqi and cm.get_character_by_cqi and cm:get_character_by_cqi(cqi)) or ch
                assert(ch_now and not ch_now:is_null_interface() and ch_now:faction():name() == owner, '目标角色已失效')
                if carrier then
                    local lv = ask(cqi, carrier.path .. '.Level')
                    assert(lv == carrier.level, '技能等级回读不一致，详见 wh3pt_skills.log')
                end
                local now = ask(cqi, 'SkillPointsAvailable')
                note('character ' .. tostring(cqi) .. ' readback: ' .. tostring(before) .. ' -> ' .. tostring(now))
                assert(now == target, '技能点回读不一致（当前 ' .. tostring(now) .. ' 点，目标 ' .. tostring(target) .. ' 点）')
                env.message('已将选中角色技能点设为 ' .. tostring(target) .. ' 点')
            end)
            env.render()
        end
        if target > before then
            carrier = inc_pref or inc_any
            assert(carrier, '当前角色没有可用于调整点数的技能')
            local cd = ch.character_details and ch:character_details()
            assert(cd and (not cd.is_null_interface or not cd:is_null_interface()), '无法获取角色详情接口')
            for _ = 1, target - before do
                cm:character_details_add_skill_point(cd, carrier.key)
                cm:remove_skill_point(lookup, carrier.key, true)
            end
        elseif target < before then
            carrier = dec_pref or dec_any or learned_any or multi_any
            assert(carrier, '当前角色没有可用于调整点数的技能')
            local mode = (carrier == dec_pref or carrier == dec_any) and 'direct'
                or (carrier == learned_any and 'learned' or 'multi')
            local cd = mode ~= 'direct' and ch.character_details and ch:character_details() or nil
            if mode ~= 'direct' then
                assert(cd and (not cd.is_null_interface or not cd:is_null_interface()), '无法获取角色详情接口')
            end
            -- Engine skill commands queue across ticks, so never poll SkillPointsAvailable in a
            -- synchronous loop: issue only the visible delta per tick and re-check after 0.1 s.
            local function drain_batch(count_to_drain, ch_cur)
                ch_cur = ch_cur or ch
                local cd_cur = (mode ~= 'direct' and ch_cur.character_details and ch_cur:character_details()) or cd
                if mode == 'learned' then
                    cm:remove_skill_point(lookup, carrier.key, false)
                elseif mode == 'multi' then
                    cm:character_details_add_skill_point(cd_cur, carrier.key)
                end
                for _ = 1, count_to_drain do
                    cm:add_skill(ch_cur, carrier.key, true, false)
                    cm:remove_skill_point(lookup, carrier.key, false)
                end
                if mode == 'learned' then
                    cm:character_details_add_skill_point(cd_cur, carrier.key)
                elseif mode == 'multi' then
                    cm:remove_skill_point(lookup, carrier.key, false)
                end
            end
            local steps, limit, passes = before - target, before - target + 99, 1
            drain_batch(steps, ch)
            note('character ' .. tostring(cqi) .. ': ' .. tostring(before) .. ' -> target ' .. tostring(target)
                .. ' via ' .. carrier.key)
            pending = true
            local function step_down()
                if token ~= generation then return end
                local ch_now = (cqi and cm.get_character_by_cqi and cm:get_character_by_cqi(cqi)) or ch
                local alive = ch_now and not ch_now:is_null_interface() and ch_now:faction():name() == owner
                local now = alive and ask(cqi, 'SkillPointsAvailable') or nil
                if alive and type(now) == 'number' and now > target and steps < limit and passes < 25 then
                    local stepped = false
                    env.guard(function()
                        local batch = math.min(now - target, limit - steps)
                        steps = steps + batch
                        passes = passes + 1
                        drain_batch(batch, ch_now)
                        stepped = true
                    end)
                    if not stepped then
                        pending = false
                        env.render()
                        return
                    end
                    env.callback(step_down, 0.1)
                    return
                end
                finish_readback()
            end
            env.callback(step_down, 0.1)
            return
        end
        note('character ' .. tostring(cqi) .. ': ' .. tostring(before) .. ' -> target ' .. tostring(target)
            .. (carrier and (' via ' .. carrier.key) or ' (no change)'))
        pending = true
        env.callback(function()
            if token ~= generation then return end
            finish_readback()
        end, 0.1)
    end
    api.reset()
    return api
end
