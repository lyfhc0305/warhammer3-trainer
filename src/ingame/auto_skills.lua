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
    local available = data.complete == true and type(data.exclusive) == 'table'
    local unavailable = '技能互斥表读取不完整，自动加点和技能点调整已暂停。请重新适配并安装。'
    local adjusting, queued, spending = {}, {}, {}
    local function in_progress(cqi)
        return adjusting[cqi] ~= nil or spending[cqi] ~= nil or (env.respeccing and env.respeccing(cqi)) == true
    end
    function api.busy(cqi) return in_progress(cqi) or queued[cqi] ~= nil end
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
        local ranks, available, locked_by_skill = {}, {}, {}
        for i = 0, count - 1 do
            local path = 'SkillList.At(' .. i .. ')'
            local status = ask(cqi, path .. '.Status')
            local key, level
            if route or status == 'active' then
                key, level = ask(cqi, path .. '.Key'), ask(cqi, path .. '.Level')
                if route and key then
                    ranks[key] = math.max(ranks[key] or 0, tonumber(level) or 0)
                    if status == 'locked_by_skill' then locked_by_skill[key] = true end
                end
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
                if ranks[key] == 0 and not choices[key] and not refused[key] and not locked_by_skill[key] then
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
            if spending[item.cqi] == run then spending[item.cqi] = nil end
            if run.token ~= generation then return end
            local ok = env.guard(function()
                local now = ask(item.cqi, 'SkillPointsAvailable')
                local now_lv = skill.path and ask(item.cqi, skill.path .. '.Level') or nil
                if (type(now_lv) == 'number' and now_lv > skill.level)
                    or (type(now) == 'number' and now < points) then
                    item.learned = item.learned + 1
                    run.learned = run.learned + 1
                elseif tries > 1 then
                    spending[item.cqi] = run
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
            -- Allocation events can queue a full-tree check for our own pick.
            -- Let this run finish its picks before that read-only check starts.
            local rank = queued[item.cqi]
            local valid = not in_progress(item.cqi) and (not rank or rank.gained == 0)
                and ch and not ch:is_null_interface() and ch:faction():name() == run.faction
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
                    spending[item.cqi] = run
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
    local function whole(n)
        return type(n) == 'number' and n >= 0 and n % 1 == 0
    end
    local function inspect_tree(ch)
        local cqi = ch:cqi()
        local count = ask(cqi, 'SkillList.Size')
        if not whole(count) or count < 1 or ask(cqi, 'HasUncommitedSkills') ~= false then return end
        local choices = exclusive[ch:character_subtype_key()] or {}
        local tree, seen, nodes = {left=0, spendable=0, points=ask(cqi, 'SkillPointsAvailable')}, {}, {}
        if not whole(tree.points) then return end
        for i = 0, count - 1 do
            local path = 'SkillList.At(' .. i .. ')'
            local bg = ask(cqi, path .. '.IsBackgroundSkill')
            if type(bg) ~= 'boolean' then return end
            if not bg then
                local key = ask(cqi, path .. '.Key')
                local lv, total = ask(cqi, path .. '.Level'), ask(cqi, path .. '.TotalLevels')
                local status = ask(cqi, path .. '.Status')
                if type(key) ~= 'string' or key == '' or key:match('[|\n]') or not whole(lv)
                    or not whole(total) or total < 1 or lv > total or type(status) ~= 'string' or status == '' then return end
                local room = status == 'locked_by_skill' and 0 or total - lv
                if seen[key] then
                    -- Several faction variants can refer to one underlying skill.
                    -- Count capacity once and never use an ambiguous node for writes.
                    seen[key].duplicate = true
                    seen[key].room = math.max(seen[key].room, room)
                else
                    seen[key] = {key=key, path=path, lv=lv, total=total, status=status, room=room}
                    nodes[#nodes+1] = seen[key]
                end
            end
        end
        for _, node in ipairs(nodes) do
            tree.left = tree.left + node.room
            local open = node.status == 'active' or node.status == 'inactive'
            if open then tree.spendable = tree.spendable + node.room end
            if not node.duplicate and not choices[node.key] then
                if node.lv == node.total and (not tree.full or node.lv > tree.full.lv) then
                    tree.full = node
                elseif node.room > 0 and open then
                    node.score = (node.lv == 0 and 2 or 0) + (node.status == 'active' and 1 or 0)
                    if not tree.carrier or node.score > tree.carrier.score then tree.carrier = node end
                    if node.status == 'active' or node.lv > 0 then
                        if not tree.direct or node.score > tree.direct.score then tree.direct = node end
                    elseif node.room >= 2 then
                        tree.multi = node
                    end
                end
            end
        end
        return tree
    end

    -- A save between commands must not lose the original level. Only the
    -- outstanding node is recorded, never a queue of future deductions.
    local function save_adjustments()
        local rows = {}
        for cqi, j in pairs(adjusting) do
            rows[#rows+1] = table.concat({cqi, j.subtype, j.key, j.lv, j.total, j.points}, '|')
        end
        local key, value = env.setting('skill_recovery', 'v1'), table.concat(rows, '\n')
        assert(cm:set_saved_value(key, value) ~= false and cm:get_saved_value(key) == value, '无法保存技能保护记录')
    end
    local function observe(j)
        local ch = cm:get_character_by_cqi(j.cqi)
        if not ch or ch:is_null_interface() then return nil, 'character missing' end
        if ch:faction():name() ~= j.owner or env.faction():name() ~= j.owner
            or ch:character_subtype_key() ~= j.subtype then return nil, 'character changed' end
        if (exclusive[j.subtype] or {})[j.key] then return nil, 'exclusive skill' end
        if ask(j.cqi, 'HasUncommitedSkills') ~= false then return nil, 'skill selection pending or unreadable' end
        -- SkillList may reorder after learning. Do not trust a stale index.
        if not j.path or ask(j.cqi, j.path .. '.Key') ~= j.key then
            local count = ask(j.cqi, 'SkillList.Size')
            if not whole(count) then return nil, 'tree unavailable' end
            local found
            for i = 0, count - 1 do
                local path = 'SkillList.At(' .. i .. ')'
                if ask(j.cqi, path .. '.Key') == j.key then
                    if found then return nil, 'ambiguous key' end
                    found = path
                end
            end
            if not found then return nil, 'missing key' end
            j.path = found
        end
        if ask(j.cqi, j.path .. '.IsBackgroundSkill') ~= false
            or ask(j.cqi, j.path .. '.TotalLevels') ~= j.total then return nil, 'skill definition changed' end
        local lv, pts = ask(j.cqi, j.path .. '.Level'), ask(j.cqi, 'SkillPointsAvailable')
        if whole(lv) and lv <= j.total and whole(pts) then return ch, lv, pts end
        return nil, 'invalid level/points ' .. tostring(lv) .. '/' .. tostring(pts)
    end
    local function warn(j, reason)
        log('skill adjustment stopped: character ' .. j.cqi .. ' ' .. j.key .. ' original level ' .. j.lv
            .. ' points ' .. j.points .. ' phase ' .. j.phase .. ' observed ' .. (j.observed or 'unknown')
            .. ' incoming ' .. (j.incoming or 0) .. ': ' .. reason)
        env.message(reason .. '，请核对角色技能和点数，详见 wh3pt_skills.log', true)
    end
    local function finish_adjustment(j, problem)
        adjusting[j.cqi] = nil
        save_adjustments()
        if j.target then
            if problem or j.points ~= j.target then
                warn(j, '技能点回读不一致，' .. (problem or '未达到目标点数'))
            else
                env.message('已将选中角色技能点设为 ' .. j.target .. ' 点')
            end
            env.render()
            return
        end
        if j.confirmed and j.confirmed > 0 then log('rank bonus: character ' .. j.cqi .. ' +' .. j.confirmed) end
        if problem then warn(j, problem)
        elseif j.auto then api.soon(0.1) end
    end
    local function park(j)
        j.parked = true
        local reason = j.phase == 'rollback' and '临时技能未能移除' or '技能等级尚未确认'
        warn(j, reason .. '，已保留记录，下个己方回合复查')
    end
    local advance
    local function later(j, phase)
        if phase then j.phase, j.tries = phase, ATTEMPTS end
        env.callback(function()
            if adjusting[j.cqi] ~= j or j.parked then return end
            if not env.guard(function() advance(j) end) and adjusting[j.cqi] == j then park(j) end
        end, 0.1)
    end
    local function free_level(j, ch, phase)
        local cd = ch:character_details()
        if not cd or (cd.is_null_interface and cd:is_null_interface()) then return park(j) end
        later(j, phase)
        -- nil is a normal return. A thrown error can also follow a queued write.
        pcall(cm.character_details_add_skill_point, cm, cd, j.key)
    end
    local function begin_point(j, ch)
        save_adjustments()
        if j.mode == 'full' then
            later(j, 'removed')
            pcall(cm.remove_skill_point, cm, j.lookup, j.key, false)
        elseif j.mode == 'direct' then
            later(j, 'spent')
            pcall(cm.add_skill, cm, ch, j.key, true, false)
        elseif j.mode == 'multi' then
            -- An inactive multi-rank node needs a free first rank before
            -- buying the next. Check both separately before taking them off.
            free_level(j, ch, 'primed')
        else
            -- Use the campaign manager's explicit ignore_skill_points flag.
            -- The details API has no such flag. Do not replay on a timeout.
            later(j, 'added')
            local ok, result = pcall(cm.add_skill, cm, ch, j.key, true, true)
            if not ok or result == false then
                log('free add_skill: character ' .. j.cqi .. ' ' .. j.key .. ': ' .. tostring(result))
            end
        end
    end
    local function rollback_bonus(j)
        j.rollback_attempted = true
        later(j, 'rollback')
        local ok, result = pcall(cm.remove_skill_point, cm, j.lookup, j.key, false)
        -- A definitive refusal permits one more compensation check in this
        -- session. Never persist a command to remove a level on loading.
        j.retry_rollback = ok and result == false and not j.retried
    end
    advance = function(j)
        local ch, lv, pts = observe(j)
        j.observed = ch and ('level ' .. lv .. ' points ' .. pts) or lv
        j.tries = j.tries - 1
        if not ch then
            if j.tries > 0 then return later(j) end
            if j.phase == 'recover' and lv == 'character missing' and env.faction():name() == j.owner then
                log('skill recovery retired: missing character ' .. j.cqi .. ' ' .. j.key)
                adjusting[j.cqi] = nil
                save_adjustments()
                return
            end
            return park(j)
        end
        -- A second rank may arrive while a temporary point is in flight.
        -- Its native point is never evidence that a refund succeeded.
        local baseline = j.points + (j.incoming or 0)
        if j.phase == 'recover' then
            -- Never replay deductions from a save. The only in-session retry
            -- follows two explicit refusals with no intervening skill changes.
            if lv == j.lv then return finish_adjustment(j) end
            if j.lv == j.total and lv == j.lv-1 then return free_level(j, ch, 'restored') end
            if j.retry_rollback and j.rank and ch:rank() == j.rank and lv == j.lv+1 and pts == j.temporary_points then
                j.retried = true
                return rollback_bonus(j)
            end
            -- A saved record has no proof that a higher level is still
            -- temporary. Keep the player's current build and retire the lock.
            -- Never infer an outstanding bonus from an old point balance.
            if lv > j.lv and (j.loaded or j.mode == 'grant' and not j.rollback_attempted) then
                log('skill recovery: character ' .. j.cqi .. ' ' .. j.key .. ' kept level ' .. lv
                    .. ' points ' .. pts .. ', released without refund')
                j.auto = false
                finish_adjustment(j)
                if not j.target then env.message('已保留角色现有技能，解除待核对状态，未追补旧点数') end
                return
            end
            return park(j)
        elseif j.phase == 'removed' and lv == j.lv-1 then
            later(j, 'paid')
            pcall(cm.add_skill, cm, ch, j.key, true, false)
            return
        elseif j.phase == 'primed' and lv == j.lv+1 then
            later(j, 'spent')
            pcall(cm.add_skill, cm, ch, j.key, true, false)
            return
        elseif j.phase == 'spent' and lv == j.lv + (j.mode == 'multi' and 2 or 1) then
            later(j, j.mode == 'multi' and 'unprime' or 'trimmed')
            pcall(cm.remove_skill_point, cm, j.lookup, j.key, false)
            return
        elseif j.phase == 'unprime' and lv == j.lv+1 then
            later(j, 'trimmed')
            pcall(cm.remove_skill_point, cm, j.lookup, j.key, false)
            return
        elseif j.phase == 'added' and lv == j.lv+1 and (pts == baseline
            or ((not j.target or (j.incoming or 0) > 0) and baseline == j.cap and pts == baseline-1)) then
            -- Filling the last currently open slot can temporarily lower the
            -- displayed cap. The higher rank must still be visible by key.
            j.temporary_points = pts
            if j.target and pts >= j.target then return rollback_bonus(j) end
            later(j, 'refunded')
            local ok, result = pcall(cm.remove_skill_point, cm, j.lookup, j.key, true)
            j.refused = ok and result == false
            return
        elseif j.phase == 'refunded' and lv == j.lv and pts == baseline+1 then
            j.confirmed = j.confirmed + 1
        elseif (j.phase == 'paid' or j.phase == 'trimmed') and lv == j.lv
            and (pts == baseline-1 or (pts == j.points and (j.points == 0 or pts == j.cap))) then
            -- A full tree can hide points. For a manual decrease the game
            -- can also cap the visible pool at the spendable skill count.
        elseif j.phase == 'restored' and lv == j.lv then
            log('restored skill after unpaid rank point: ' .. j.cqi)
            return finish_adjustment(j)
        elseif j.tries > 0 then
            return later(j)
        elseif j.phase == 'paid' and lv == j.lv-1 then
            return free_level(j, ch, 'restored')
        elseif j.phase == 'spent' and j.mode == 'multi' and lv == j.lv+1 then
            -- Only the temporary first rank landed. Do not issue a second removal.
            later(j, 'rollback')
            pcall(cm.remove_skill_point, cm, j.lookup, j.key, false)
            return
        elseif j.phase == 'refunded' and j.refused and lv == j.lv+1 and pts == j.temporary_points then
            -- Explicit rejection only. Undo exactly the verified temporary
            -- level without a refund. Never reissue an ambiguous removal.
            return rollback_bonus(j)
        elseif lv == j.lv then
            if j.target then return finish_adjustment(j, '调整未生效') end
            return finish_adjustment(j, j.lv == j.total and '满树清理未确认' or '额外技能点未确认到账')
        else
            return park(j)
        end
        j.left, j.points, j.incoming = j.left-1, pts, 0
        if j.left == 0 or j.target == pts then return finish_adjustment(j) end
        begin_point(j, ch)
    end
    local function recover_adjustments()
        for _, j in pairs(adjusting) do
            if j.parked then
                j.parked = false
                later(j, 'recover')
            end
        end
    end
    local function launch(ch, tree, j, mode, count, auto, target)
        local cd = ch:character_details()
        assert(cd and (not cd.is_null_interface or not cd:is_null_interface()) and cm.remove_skill_point
            and cm.character_details_add_skill_point and cm.add_skill, '无法使用技能点调整接口')
        local cqi = ch:cqi()
        j.cqi, j.owner, j.subtype = cqi, ch:faction():name(), ch:character_subtype_key()
        j.rank, j.mode, j.auto, j.target = ch.rank and ch:rank(), mode, auto, target
        j.cap, j.capacity = tree.spendable, tree.left
        j.lookup = cm.char_lookup_str and cm:char_lookup_str(cqi) or ('character_cqi:' .. cqi)
        j.left, j.points, j.confirmed, j.phase = count, tree.points, 0, 'start'
        adjusting[cqi] = j
        if not env.guard(function() begin_point(j, ch) end) then adjusting[cqi] = nil end
    end
    -- Manual point changes use the same lock, recovery record and verified
    -- moves as rank adjustments. Only one skill command can be in flight.
    function api.adjust_points(ch, target)
        local cqi = ch:cqi()
        assert(available, unavailable)
        assert(not api.busy(cqi), '该角色技能点仍在核对，请稍后重试')
        assert(ch:faction():name() == env.faction():name() and ask(cqi, 'IsPlayerCharacter') ~= false,
            '只能修改当前玩家角色的技能点')
        assert(ask(cqi, 'HasUncommitedSkills') ~= true, '请先确认或取消原生界面中尚未提交的技能选择')
        local tree = assert(inspect_tree(ch), '无法完整读取角色技能树或点数，请稍后重试')
        local before = tree.points
        if target == before then env.message('选中角色当前已有 ' .. target .. ' 点技能点'); return end
        local j, mode, count
        if target > before then
            assert(target <= tree.spendable, '目标点数超出当前可分配技能上限（最多 ' .. tree.spendable .. ' 点）')
            j, mode, count = tree.carrier, 'grant', target-before
        else
            j = tree.direct or tree.full or tree.multi
            mode = tree.direct and 'direct' or tree.full and 'full' or 'multi'
            count = before-target + 99
        end
        assert(j, '当前角色没有可用于调整点数的普通技能')
        log('skill_points: character ' .. cqi .. ': ' .. before .. ' -> target ' .. target .. ' via ' .. j.key)
        env.message('正在逐点调整技能点，请等待核对完成')
        launch(ch, tree, j, mode, count, false, target)
    end
    local function reconcile(item, retry)
        local cqi = item.cqi
        if queued[cqi] ~= item then return end
        local ch = cm:get_character_by_cqi(cqi)
        if not ch or ch:is_null_interface() or ch:faction():name() ~= item.owner or env.faction():name() ~= item.owner
            or ch:character_subtype_key() ~= item.subtype then queued[cqi] = nil; return end
        if item.gained == 0 and item.bonus == 0 and not in_progress(cqi)
            and ask(cqi, 'SkillPointsAvailable') == 0 then
            queued[cqi] = nil
            return
        end
        local tree = not in_progress(cqi) and inspect_tree(ch)
        if not tree and retry > 0 then
            env.callback(function() env.guard(function() reconcile(item, retry-1) end) end, 0.25)
            return
        end
        queued[cqi] = nil
        if not tree then
            if item.bonus > 0 then env.message('未能补发技能点，请检查技能树或未确认的技能选择', true) end
            return
        end
        local full = tree.left == 0
        -- Future unlocks count as capacity. If the game hides a refund, the
        -- verification step stops the batch without claiming the hidden point.
        local count = full and math.max(tree.points, item.gained) or math.min(item.bonus, tree.left - tree.points)
        if count <= 0 then
            if item.gained > 0 then api.soon(0.1) end
            return
        end
        local j = full and tree.full or tree.carrier
        if not j then
            if not full then env.message('未能补发技能点，当前没有可用于调整点数的普通技能', true) end
            return
        end
        launch(ch, tree, j, full and 'full' or 'grant', count, item.gained > 0)
    end
    local function schedule(ch, owner, gained)
        if not available then
            if gained > 0 and per_rank > 1 then env.message(unavailable, true) end
            return
        end
        local cqi = ch:cqi()
        local current = adjusting[cqi]
        if gained > 0 and current and not current.parked and current.owner == owner
            and current.subtype == ch:character_subtype_key() then
            current.incoming = (current.incoming or 0) + gained
            current.retry_rollback = false
            if current.auto and (current.phase == 'added' or current.phase == 'refunded') then
                local remaining = current.capacity - current.points - current.incoming
                current.left = math.max(1, math.min(remaining, current.left + gained * (per_rank-1)))
                return
            elseif current.auto and (current.phase == 'removed' or current.phase == 'paid') then
                current.left = current.left + gained
                return
            elseif current.target then
                -- Finish only the current step, then re-read the new rank.
                current.left = 1
            end
        end
        local item = queued[cqi]
        if not item then
            item = {cqi=cqi, owner=owner, subtype=ch:character_subtype_key(), bonus=0, gained=0}
            queued[cqi] = item
            env.callback(function()
                if not env.guard(function() reconcile(item, ATTEMPTS) end) and queued[cqi] == item then queued[cqi] = nil end
            end, 0.05)
        end
        item.gained = item.gained + gained
        item.bonus = item.bonus + gained * (per_rank - 1)
    end
    function api.reset()
        local saved = cm:get_saved_value(env.setting('points_per_rank', 'value'))
        adjusting, queued, spending = {}, {}, {}
        per_rank, last_rank = valid_rate(saved) and saved or 1, {}
        generation, running, waiting, again = generation + 1, false, false, false
        enabled = available and cm:get_saved_value(env.setting('auto_skills', 'enabled')) == true
        local rows = cm:get_saved_value(env.setting('skill_recovery', 'v1'))
        if not available or type(rows) ~= 'string' or rows == '' then return end
        local owner = env.faction():name()
        for line in rows:gmatch('[^\n]+') do
            local cqi, subtype, key, lv, total, pts = line:match('^(%d+)|([^|]+)|([^|]+)|(%d+)|(%d+)|(%d+)$')
            if cqi and tonumber(lv) <= tonumber(total) and tonumber(total) > 0 then
                adjusting[tonumber(cqi)] = {cqi=tonumber(cqi), owner=owner, subtype=subtype, key=key,
                    lv=tonumber(lv), total=tonumber(total), points=tonumber(pts), parked=true, loaded=true}
            end
        end
        recover_adjustments()
    end
    local function is_human_faction(f)
        return f and (not f.is_null_interface or not f:is_null_interface())
            and (not f.is_human or f:is_human())
    end
    core:remove_listener('wh3pt_auto_skills_turn')
    core:add_listener('wh3pt_auto_skills_turn', 'FactionTurnStart', function(c)
        return not (cm.is_multiplayer and cm:is_multiplayer()) and is_human_faction(c:faction())
    end, function(c)
        env.guard(function()
            if cm.is_multiplayer and cm:is_multiplayer() then return end
            local f = c:faction()
            if f and (not f.is_null_interface or not f:is_null_interface())
                and (not f.is_human or f:is_human()) and f:name() == env.faction():name() then
                recover_adjustments()
                api.soon(0.5)
            end
        end)
    end, true)
    core:remove_listener('wh3pt_auto_skills_rank')
    core:add_listener('wh3pt_auto_skills_rank', 'CharacterRankUp', function(c)
        if cm.is_multiplayer and cm:is_multiplayer() then return false end
        local ch = c:character()
        return ch and not ch:is_null_interface() and is_human_faction(ch:faction())
    end, function(c)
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
    core:add_listener('wh3pt_full_skill_tree', 'CharacterSkillPointAllocated', function(c)
        if cm.is_multiplayer and cm:is_multiplayer() then return false end
        local ch = c:character()
        return ch and not ch:is_null_interface() and is_human_faction(ch:faction())
    end, function(c)
        env.guard(function()
            if cm.is_multiplayer and cm:is_multiplayer() then return end
            local ch = c:character()
            if ch:is_null_interface() then return end
            local current = adjusting[ch:cqi()]
            if current then
                current.retry_rollback = false
                return
            end
            local owner = env.faction():name()
            if ch:faction():name() == owner and not (ch:has_military_force() and ch:military_force():is_armed_citizenry()) then
                schedule(ch, owner, 0)
            end
        end)
    end, true)
    api.reset()
    return api
end
