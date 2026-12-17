-- Campaign army ranks and selected character skill points use live game interfaces.
local function create_target_actions(env)
    local pending, generation = false, 0
    local function selected_character()
        local f = env.faction()
        local ch = env.character and env.character()
        assert(ch and not ch:is_null_interface() and ch:faction():name() == f:name(), '请先选中我方在役领主或英雄')
        assert(not ch:is_wounded(), '请先选中我方在役领主或英雄')
        local garrison = ch:has_military_force() and ch:military_force():is_armed_citizenry()
        assert(not garrison, '请先选中我方在役领主或英雄')
        return ch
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
        local expected_count = #units
        local fallback_units = (not cm.get_character_by_cqi) and units or nil
        local errors = {}
        for _, unit in ipairs(units) do
            local ok, err = pcall(function()
                local before = unit:experience_level()
                if before ~= target then cm:add_experience_to_unit(unit, target - before) end
            end)
            if not ok then errors[#errors + 1] = tostring(err) end
        end
        units = nil
        local token = generation
        pending = true
        env.callback(function()
            if token ~= generation then return end
            pending = false
            env.guard(function()
                local check_units = fallback_units or {}
                if cqi and cm.get_character_by_cqi then
                    local ch_now = cm:get_character_by_cqi(cqi)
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
                end
                local passed = 0
                for _, unit in ipairs(check_units) do
                    local ok, actual = pcall(function()
                        assert(not unit:is_null_interface() and unit:faction():name() == owner, '目标部队已失效')
                        return unit:experience_level()
                    end)
                    if ok and actual == target then passed = passed + 1 end
                end
                assert(passed == expected_count, '等级设置未全部生效：' .. passed .. '/' .. expected_count .. ' 队达到 ' .. target .. ' 级' .. (#errors > 0 and ('；' .. errors[1]) or ''))
                env.message('本军队 ' .. passed .. ' 队部队已设为 ' .. target .. ' 级；领主/英雄未修改')
            end)
            env.render()
        end, 0.1)
    end
    function api.skill_points(target)
        assert(not pending, '请等待上次操作回读')
        assert(type(target) == 'number' and target >= 0 and target <= 99 and target % 1 == 0, '技能点须为 0～99 的整数')
        local ch = selected_character()
        env.adjust_points(ch, target)
    end
    api.reset()
    return api
end
