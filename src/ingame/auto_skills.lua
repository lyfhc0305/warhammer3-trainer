-- Spends the skill points of the player's lords and heroes. The skill tree says what is
-- open: Status 'active' is a skill the character may put points in (a rank-locked skill
-- turns 'active' on the rank-up, never 'inactive'), and the next level must not be rank
-- locked. add_skill then spends a real point the way CA's own start-up scripts do, with
-- the engine's requirement check off, since this file has made it. Choices between
-- options (mounts, lores, god blessings) stay with the player, and the skills CA's AI
-- calls useless come last.
local function create_auto_skills(env)
    local api, enabled, running, waiting, again, generation = {}, false, false, false, false, 0
    local data = env.data or {}
    local exclusive, useless = data.exclusive or {}, data.useless or {}
    local available = data.complete == true
    local unavailable = '技能互斥表读取不完整，自动加点已暂停。请重新适配并安装。'
    function api.available() return available end
    -- A character whose picks keep failing is skipped; a run never loops forever.
    local MAX_FAILURES, MAX_STEPS, ATTEMPTS = 3, 400, 5
    -- Runs happen at turn start and after battles, when lua_mod_log.txt is about to be
    -- emptied; the file keeps what they did.
    local trace = env.journal and env.journal('wh3pt_skills.log', 1024 * 1024)
    local function log(text)
        (ModLog or out)('[WH3PT skills] ' .. text)
        if trace then trace(text) end
    end
    -- Characters are read through their native context, by cqi, the way CA's own
    -- scripts read a faction. Anything unreadable comes back as nil.
    local function ask(cqi, expression)
        if type(common) ~= 'table' or type(common.get_context_value) ~= 'function' then return nil end
        local ok, value = pcall(common.get_context_value, 'CcoCampaignCharacter', cqi, expression)
        if ok then return value end
        return nil
    end
    local function load_template(subtype)
        local value = cm:get_saved_value(env.setting('skill_route', subtype))
        if type(value) ~= 'string' then return nil end
        local policy, keys = value:match('^(%a+)|(.+)$')
        if policy ~= 'wait' and policy ~= 'skip' then return nil end
        local route = {policy = policy, keys = {}}
        for key in keys:gmatch('[^|]+') do
            route.keys[#route.keys + 1] = key
        end
        return route
    end
    -- Snapshot the selected character's actual tree, including rank-locked nodes.
    function api.editor(cqi)
        if not available then return nil, unavailable end
        local ch = cqi and cm:get_character_by_cqi(cqi)
        if not ch or ch:is_null_interface() or ch:faction():name() ~= env.faction():name() then
            return nil, '请先在地图上选中我方领主或英雄'
        end
        local subtype = ch:character_subtype_key()
        local count = ask(cqi, 'SkillList.Size')
        if type(count) ~= 'number' or count < 1 then return nil, '暂时读不到该角色的技能树' end
        local route = load_template(subtype) or {policy = 'wait', keys = {}}
        route.subtype, route.faction, route.options, route.names = subtype, env.faction():name(), {}, {}
        local choices = exclusive[subtype] or {}
        for i = 0, count - 1 do
            local path = 'SkillList.At(' .. i .. ')'
            local key = ask(cqi, path .. '.Key')
            if type(key) == 'string' and key ~= '' and not key:match('|') and not route.names[key]
                and not choices[key] and ask(cqi, path .. '.IsBackgroundSkill') == false then
                local loc = 'character_skills_localised_name_' .. key
                local name = common.get_localised_string and common.get_localised_string(loc)
                route.names[key] = name and name ~= '' and name ~= loc and name or key
                route.options[#route.options + 1] = key
            end
        end
        return route
    end
    function api.save_template(cqi, draft)
        local current, err = api.editor(cqi)
        if not current or current.subtype ~= draft.subtype or current.faction ~= draft.faction then
            return false, err or '角色类型已变化，请重新打开模板'
        end
        if #draft.keys > 3 or (draft.policy ~= 'wait' and draft.policy ~= 'skip') then
            return false, '模板设置无效'
        end
        local seen = {}
        for _, key in ipairs(draft.keys) do
            if not current.names[key] or seen[key] then return false, '请移除重复或已不在技能树中的技能' end
            seen[key] = true
        end
        local value = #draft.keys > 0 and draft.policy .. '|' .. table.concat(draft.keys, '|') or ''
        cm:set_saved_value(env.setting('skill_route', current.subtype), value)
        return true, #draft.keys > 0 and '已保存同类型角色的加点模板' or '已恢复默认加点顺序'
    end
    -- Skills that can take a point now, best first: useful before useless, then left
    -- to right and top to bottom as the tree is drawn.
    local function candidates(cqi, subtype, refused, route)
        local count = ask(cqi, 'SkillList.Size')
        if type(count) ~= 'number' then return nil end
        local found, statuses, choices, skipped = {}, {}, exclusive[subtype] or {}, 0
        local ranks, available = {}, {}
        for i = 0, count - 1 do
            local path = 'SkillList.At(' .. i .. ')'
            local status = ask(cqi, path .. '.Status')
            local key, level
            if route or status == 'active' then
                key, level = ask(cqi, path .. '.Key'), ask(cqi, path .. '.Level')
                if route and key then ranks[key] = math.max(ranks[key] or 0, tonumber(level) or 0) end
            end
            if status == 'active' then
                local levels = ask(cqi, path .. '.TotalLevels')
                if type(level) == 'number' and type(levels) == 'number' and level >= levels then
                    status = 'complete'
                elseif ask(cqi, path .. '.IsBackgroundSkill') == false
                    and type(level) == 'number' and type(levels) == 'number' and level < levels then
                    local next_locked = ask(cqi, path .. '.NextLevelContext.IsLocked')
                    if next_locked == true then
                        status = 'locked_upgrade_rank'
                    elseif next_locked ~= false then
                        status = 'next_level_unread'
                    elseif type(key) == 'string' and choices[key] then
                        skipped = skipped + 1
                    elseif type(key) == 'string' and key ~= '' and not refused[key] then
                        found[#found + 1] = {key = key, path = path, level = level, useless = useless[key] == true,
                            x = tonumber(ask(cqi, path .. '.Indent')) or 0, y = tonumber(ask(cqi, path .. '.Tier')) or 0}
                        available[key] = found[#found]
                    end
                end
            end
            statuses[tostring(status)] = (statuses[tostring(status)] or 0) + 1
        end
        if route then
            for _, key in ipairs(route.keys) do
                -- Each priority buys its first rank. Other variants of the same
                -- subtype can lack a node entirely; never reserve points for it.
                if ranks[key] == 0 and not choices[key] then
                    if available[key] then return {available[key]}, statuses, skipped end
                    if route.policy == 'wait' then return {}, statuses, skipped, key end
                end
            end
        end
        table.sort(found, function(a, b)
            if a.useless ~= b.useless then return b.useless end
            if a.x ~= b.x then return a.x < b.x end
            if a.y ~= b.y then return a.y < b.y end
            return a.key < b.key
        end)
        return found, statuses, skipped
    end
    local function describe(statuses)
        local parts = {}
        for status, count in pairs(statuses) do parts[#parts + 1] = status .. '=' .. count end
        table.sort(parts)
        return table.concat(parts, ' ')
    end
    local function finish(run)
        running = false
        log('run: ' .. #run.queue .. ' characters; learned ' .. run.learned .. ' for ' .. run.characters
            .. ', left to the player ' .. run.left .. ', failed ' .. run.failed .. ', unreadable ' .. run.unread)
        if run.learned > 0 or run.failed > 0 then
            local parts = {'自动加点：' .. run.characters .. ' 名角色学习了 ' .. run.learned .. ' 个技能'}
            if run.left > 0 then parts[#parts + 1] = run.left .. ' 名角色的剩余点数只能用在多选一或未解锁的技能上，留给你' end
            if run.failed > 0 then parts[#parts + 1] = run.failed .. ' 次未生效，详见 wh3pt_skills.log' end
            if run.reserved > 0 then parts[#parts + 1] = run.reserved .. ' 名角色按模板留点' end
            env.message(table.concat(parts, '；'), run.failed > 0)
            env.render()
        elseif run.announce then
            if run.unread > 0 then
                env.message('自动加点已开，但读不到角色的技能树，详见 wh3pt_skills.log', true)
            elseif run.reserved > 0 then
                env.message('自动加点：' .. run.reserved .. ' 名角色按模板留点等待')
            elseif run.left > 0 then
                env.message('自动加点已开：' .. run.left .. ' 名角色只剩多选一或未解锁的技能，留给你')
            else
                env.message('自动加点已开：现在没有待分配的技能点')
            end
        end
        if again then
            again = false
            api.soon(0.1)
        end
    end
    local step
    -- add_skill lands between ticks; judge it spent when the node level advances
    -- or the available pool shrinks, retrying briefly if the engine tick has not yet committed.
    local function await(run, item, skill, points, tries)
        env.callback(function()
            if run.token ~= generation then return end
            local ok = env.guard(function()
                local now = ask(item.cqi, 'SkillPointsAvailable')
                local now_lv = skill.path and ask(item.cqi, skill.path .. '.Level') or nil
                if (type(now_lv) == 'number' and now_lv > skill.level)
                    or (type(now) == 'number' and now < points) then
                    item.learned = item.learned + 1
                    run.learned = run.learned + 1
                elseif tries > 1 then
                    return await(run, item, skill, points, tries - 1)
                else
                    item.refused[skill.key] = true
                    item.failures = item.failures + 1
                    run.failed = run.failed + 1
                    log('not learned: ' .. skill.key .. ' for character ' .. tostring(item.cqi)
                        .. ', points ' .. tostring(points) .. ' -> ' .. tostring(now))
                end
                step(run)
            end)
            if not ok then running = false end
        end, 0.1)
    end
    step = function(run)
        while run.next <= #run.queue and run.steps < MAX_STEPS do
            local item = run.queue[run.next]
            local ch = cm:get_character_by_cqi(item.cqi)
            local valid = ch and not ch:is_null_interface() and ch:faction():name() == run.faction
            local points = valid and ask(item.cqi, 'SkillPointsAvailable') or nil
            if valid and type(points) ~= 'number' then
                run.unread = run.unread + 1
                log('cannot read the skill points of character ' .. tostring(item.cqi))
            elseif valid and points > 0 and item.failures < MAX_FAILURES
                -- Picks the player has made but not confirmed in the skill tree win.
                and ask(item.cqi, 'HasUncommitedSkills') == false then
                local list, statuses, skipped, reserved = candidates(item.cqi, item.subtype, item.refused, load_template(item.subtype))
                if not list then
                    run.unread = run.unread + 1
                    log('cannot read the skill tree of character ' .. tostring(item.cqi))
                elseif list[1] then
                    run.steps = run.steps + 1
                    local skill = list[1]
                    local key = skill.key
                    local ok, err = pcall(function() cm:add_skill(ch, key, true, false) end)
                    log((ok and 'add_skill ' or 'add_skill failed ') .. key .. ' for character ' .. tostring(item.cqi)
                        .. (ok and '' or (': ' .. tostring(err))))
                    return await(run, item, skill, points, ok and ATTEMPTS or 1)
                elseif reserved then
                    run.reserved = run.reserved + 1
                    log('character ' .. item.cqi .. ' reserves points for ' .. reserved)
                else
                    run.left = run.left + 1
                    log('character ' .. tostring(item.cqi) .. ' keeps ' .. points .. ' points; '
                        .. skipped .. ' choices left to the player; ' .. describe(statuses))
                end
            end
            if item.learned > 0 then run.characters = run.characters + 1 end
            run.next = run.next + 1
        end
        if run.steps >= MAX_STEPS then log('stopped after ' .. MAX_STEPS .. ' skills') end
        finish(run)
    end
    function api.enabled() return enabled end
    function api.check(announce)
        if not enabled then return end
        if running then again = true; return end
        -- Points are spent on the player's own turn, as a click would be.
        if not cm:is_local_players_turn(true) then return end
        local f, queue = env.faction(), {}
        local list = f:character_list()
        for i = 0, list:num_items() - 1 do
            local ch = list:item_at(i)
            if not ch:is_null_interface() then
                queue[#queue + 1] = {cqi = ch:cqi(), subtype = ch:character_subtype_key(),
                    refused = {}, failures = 0, learned = 0}
            end
        end
        generation = generation + 1
        running = true
        local run = {token = generation, queue = queue, next = 1, faction = f:name(), steps = 0,
            learned = 0, failed = 0, characters = 0, left = 0, reserved = 0, unread = 0, announce = announce}
        if not env.guard(function() step(run) end) then running = false end
    end
    -- Rank-ups arrive in bursts after a battle; one run picks them all up.
    function api.soon(delay)
        if waiting or not enabled then return end
        waiting = true
        env.callback(function()
            waiting = false
            env.guard(function() api.check() end)
        end, delay)
    end
    function api.toggle(value)
        env.faction()
        if not available and value ~= false then env.message(unavailable); return end
        enabled = value == nil and not enabled or value == true
        cm:set_saved_value(env.setting('auto_skills', 'enabled'), enabled)
        generation, running, waiting, again = generation + 1, false, false, false
        env.message(enabled and '自动加点已开：回合开始和角色升级时分配技能点' or '自动加点已关闭；已学的技能保留')
        -- A click means now. An explicit value is an undo, which only restores the switch.
        if enabled and value == nil then api.check(true) end
    end
    local per_rank, last_rank = 1, {}
    local function valid_rate(n)
        return type(n) == 'number' and n >= 1 and n <= 10 and n % 1 == 0
    end
    function api.per_rank() return per_rank end
    function api.set_per_rank(n)
        assert(valid_rate(n), '每级技能点须为 1～10 的整数')
        cm:set_saved_value(env.setting('points_per_rank', 'value'), n)
        per_rank = n
    end
    -- Count future ranks as capacity. A greyed-out or rank-locked skill
    -- is not a completed tree. Only permanent skill exclusions are ignored.
    local function inspect_tree(ch)
        local cqi = ch:cqi()
        local count = ask(cqi, 'SkillList.Size')
        if not count or count < 1 or ask(cqi, 'HasUncommitedSkills') ~= false then return end
        local choices = exclusive[ch:character_subtype_key()] or {}
        local tree = {left=0, points=ask(cqi, 'SkillPointsAvailable')}
        if type(tree.points) ~= 'number' or tree.points < 0 then return end
        for i = 0, count - 1 do
            local path = 'SkillList.At(' .. i .. ')'
            local bg = ask(cqi, path .. '.IsBackgroundSkill')
            if bg == nil then return end
            if not bg then
                local key = ask(cqi, path .. '.Key')
                local lv, total = ask(cqi, path .. '.Level'), ask(cqi, path .. '.TotalLevels')
                local status = ask(cqi, path .. '.Status')
                if type(key) ~= 'string' or key == '' or type(lv) ~= 'number' or type(total) ~= 'number'
                    or total < 1 or lv < 0 or lv > total or not status then return end
                if lv < total and status ~= 'locked_by_skill' then
                    tree.left = tree.left + total - lv
                    if not choices[key] and (status == 'active' or status == 'inactive') then
                        if not tree.key or status == 'active' then tree.key = key end
                    end
                elseif lv == total and not choices[key] and (not tree.full or lv > tree.full.lv) then
                    tree.full = {key=key, path=path, lv=lv}
                end
            end
        end
        return tree
    end
    local adjusting, queued = {}, {}
    local function reconcile(cqi, owner, bonus, gained, retry)
        local ch = cm:get_character_by_cqi(cqi)
        if not ch or ch:is_null_interface() or ch:faction():name() ~= owner or env.faction():name() ~= owner then return end
        local tree = inspect_tree(ch)
        if not tree or adjusting[cqi] then
            if retry > 0 then
                env.callback(function() env.guard(function() reconcile(cqi, owner, bonus, gained, retry-1) end) end, 0.25)
            elseif bonus > 0 then
                env.message('未能补发技能点，请检查技能树或未确认的技能选择', true)
            end
            return
        end
        local lookup = cm.char_lookup_str and cm:char_lookup_str(cqi) or ('character_cqi:' .. cqi)
        if tree.left == 0 then
            local full = tree.full
            -- A full tree can report zero *spendable* points. In that case
            -- only account for the native points of this exact rank event.
            local count = math.max(tree.points, gained)
            if not full or count == 0 then return end
            local cd = ch:character_details()
            assert(cd and (not cd.is_null_interface or not cd:is_null_interface()) and cm.remove_skill_point and cm.add_skill and cm.character_details_add_skill_point,
                '无法使用技能点清理接口')
            adjusting[cqi] = true
            -- Relearn one ordinary skill at its original level, paying one
            -- point each time. Never remove a second level before readback.
            local function drain(left)
                local current = cm:get_character_by_cqi(cqi)
                if not current or current:is_null_interface() or current:faction():name() ~= owner
                    or ask(cqi, full.path .. '.Key') ~= full.key then adjusting[cqi] = nil; return end
                local lv = ask(cqi, full.path .. '.Level')
                if lv == full.lv - 1 then
                    cm:character_details_add_skill_point(current:character_details(), full.key)
                    adjusting[cqi] = nil
                    log('restored skill after unpaid rank point: ' .. cqi)
                    return
                end
                if left <= 0 or lv ~= full.lv or ask(cqi, 'HasUncommitedSkills') ~= false then
                    adjusting[cqi] = nil
                    return
                end
                env.callback(function()
                    if not env.guard(function() drain(left-1) end) then adjusting[cqi] = nil end
                end, 0.1)
                cm:remove_skill_point(lookup, full.key, false)
                cm:add_skill(current, full.key, true, false)
            end
            drain(count)
            return
        end
        bonus = math.min(bonus, tree.left - tree.points)
        if bonus <= 0 then return end
        if not tree.key then
            env.message('未能补发技能点，当前没有可用于调整点数的普通技能', true)
            return
        end
        local cd = ch:character_details()
        assert(cd and (not cd.is_null_interface or not cd:is_null_interface()) and cm.remove_skill_point
            and cm.character_details_add_skill_point, '无法使用升级技能点接口')
        for _ = 1, bonus do
            cm:character_details_add_skill_point(cd, tree.key)
            cm:remove_skill_point(lookup, tree.key, true)
        end
        log('rank bonus: character ' .. cqi .. ' +' .. bonus)
    end
    local function schedule(ch, owner, gained)
        local cqi = ch:cqi()
        local item = queued[cqi]
        if not item then
            item = {bonus=0, gained=0}
            queued[cqi] = item
            env.callback(function()
                if queued[cqi] ~= item then return end
                queued[cqi] = nil
                env.guard(function() reconcile(cqi, owner, item.bonus, item.gained, 3) end)
            end, 0.05)
        end
        item.gained = item.gained + gained
        item.bonus = item.bonus + gained * (per_rank - 1)
    end
    function api.reset()
        local saved = cm:get_saved_value(env.setting('points_per_rank', 'value'))
        adjusting, queued = {}, {}
        per_rank, last_rank = valid_rate(saved) and saved or 1, {}
        generation, running, waiting, again = generation + 1, false, false, false
        enabled = available and cm:get_saved_value(env.setting('auto_skills', 'enabled')) == true
    end
    core:remove_listener('wh3pt_auto_skills_turn')
    core:add_listener('wh3pt_auto_skills_turn', 'FactionTurnStart', true, function(c)
        env.guard(function()
            if enabled and c:faction():name() == env.faction():name() then api.soon(0.5) end
        end)
    end, true)
    core:remove_listener('wh3pt_auto_skills_rank')
    core:add_listener('wh3pt_auto_skills_rank', 'CharacterRankUp', true, function(c)
        env.guard(function()
            if cm.is_multiplayer and cm:is_multiplayer() then return end
            local ch, owner = c:character(), env.faction():name()
            if ch:is_null_interface() or ch:faction():name() ~= owner then return end
            if enabled then api.soon(0.3) end
            if not ch.rank or not c.ranks_gained then return end
            if ch:has_military_force() and ch:military_force():is_armed_citizenry() then return end
            local cqi, rank, gained = ch:cqi(), ch:rank(), c:ranks_gained()
            if last_rank[cqi] then gained = math.min(gained, rank - last_rank[cqi]) end
            if gained < 1 then return end
            last_rank[cqi] = rank
            schedule(ch, owner, gained)
        end)
    end, true)
    core:remove_listener('wh3pt_full_skill_tree')
    core:add_listener('wh3pt_full_skill_tree', 'CharacterSkillPointAllocated', true, function(c)
        env.guard(function()
            if cm.is_multiplayer and cm:is_multiplayer() then return end
            local ch = c:character()
            if ch:is_null_interface() or adjusting[ch:cqi()] then return end
            local owner = env.faction():name()
            if ch:faction():name() == owner and not (ch:has_military_force() and ch:military_force():is_armed_citizenry()) then
                schedule(ch, owner, 0)
            end
        end)
    end, true)
    api.reset()
    return api
end
