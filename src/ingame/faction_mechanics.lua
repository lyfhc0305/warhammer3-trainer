-- Faction actions with targets other than a simple faction-wide balance.
-- Deferred checks resolve interfaces again. Only numbers and keys survive a tick.
local function create_faction_mechanics(env, verify, integer, limits)
    local api, data = {}, env.data
    local TAMURKHAN, FESTUS = 'wh3_dlc25_nur_tamurkhan', 'wh3_dlc20_chs_festus'
    local function valid(obj) return obj and (not obj.is_null_interface or not obj:is_null_interface()) end
    local function localised(key, fallback)
        if common and common.get_localised_string then
            local ok, text = pcall(common.get_localised_string, key)
            if ok and text and text ~= '' and text ~= key then return text end
        end
        return fallback
    end
    local function add(info, row)
        info.actions[#info.actions+1] = row
    end

    -- Fealty is advanced only to the next native milestone. Triggering both
    -- branches in one change loses the first unlock in the vanilla listener.
    local function chieftains(f)
        local rows, agents, allowed, ready = {}, {}, {}, 0
        local list = f:character_list()
        for i=0,list:num_items()-1 do
            local ch = list:item_at(i)
            if valid(ch) and ch.character_subtype_key then agents[ch:character_subtype_key()] = ch end
        end
        for i, def in ipairs(data.chieftains or {}) do
            local ch, r = agents[def.agent], env.resource(def)
            local row = {id='chief_' .. i, index=i, def=def, label=def.label, hint='尚未招募', button='未招募'}
            if ch and r then
                local n = r:value()
                local points = ch.trait_points and ch:trait_points(def.trait) or 0
                local function has(tier)
                    return f.has_effect_bundle and f:has_effect_bundle(def.id .. '_tier_' .. tier)
                end
                local tier = has(4) and 4 or has(3) and 3 or has(2) and 2 or
                    (points >= 2 and 3 or points >= 1 and 2 or 1)
                row.value, row.tier = n, tier
                for j, key in ipairs(def.units) do if j <= tier then allowed[key] = true end end
                row.hint, row.button = '效忠 ' .. n .. ' / ' .. def.third, '等待事件'
                if tier == 4 then row.button = '已完成'
                elseif tier == 3 then row.button = '任务战'
                elseif ch.is_wounded and ch:is_wounded() then row.button = '受伤中'
                elseif tier == 1 and n < def.second then row.target = def.second
                elseif tier == 2 and n >= def.second and n < def.third then row.target = def.third end
                if row.target then
                    row.button, row.enabled = '升至 ' .. row.target, true
                    ready = ready + 1
                end
            end
            rows[#rows+1] = row
        end
        table.sort(rows, function(a,b)
            if (a.value ~= nil) ~= (b.value ~= nil) then return a.value ~= nil end
            return a.index < b.index
        end)
        return rows, allowed, ready
    end
    local function advance(f, id, expected)
        local plans = {}
        for _, row in ipairs(chieftains(f)) do
            if row.enabled and (id == 'chiefs' or id == row.id) then
                assert(not expected or id == 'chiefs' or row.target == expected, '酋长进度已改变，请刷新')
                plans[#plans+1] = row
            end
        end
        assert(#plans > 0, '没有可升阶的已招募酋长')
        for _, row in ipairs(plans) do
            cm:faction_add_pooled_resource(f:name(), row.def.id, row.def.gain, row.target - row.value)
        end
        verify(function()
            local current = {}
            for _, row in ipairs(chieftains(env.faction())) do current[row.id] = row end
            for _, plan in ipairs(plans) do
                local actual = current[plan.id]
                if not actual or actual.value ~= plan.target then return false, plan.label .. '效忠度未达到目标' end
                if actual.tier <= plan.tier then return false, plan.label .. '效忠已增加，等待游戏升阶事件' end
            end
            return true, #plans == 1 and plans[1].label .. '效忠提升至 ' .. plans[1].target
                or '已提升 ' .. #plans .. ' 名酋长的效忠度'
        end)
    end

    local function symptoms(f, blessing)
        local festus, keys = f:name() == FESTUS, {}
        for part, count in pairs({battle=7, force=6, settlement=5}) do
            for n=1,count do
                local key = 'wh3_dlc25_nur_' .. part .. '_' .. n
                if festus and (part == 'force' and n == 5 or part == 'settlement' and n == 3) then key = key .. '_festus' end
                keys[key] = true
            end
        end
        local list, locked, total = f:plagues():plague_component_list(), {}, 0
        for i=0,list:num_items()-1 do
            local c = list:item_at(i)
            local key = c:key()
            if keys[key] and (not blessing or c:has_state('UNLOCKED')) then
                keys[key], total = nil, total + 1
                if not c:has_state(blessing and 'BLESSED' or 'UNLOCKED') then locked[#locked+1] = key end
            end
        end
        return locked, total
    end
    local function change_symptoms(f, blessing)
        local locked, total = symptoms(f, blessing)
        local action = blessing and '祝福' or '解锁'
        assert(#locked > 0, '没有可' .. action .. '的普通症状')
        for _, key in ipairs(locked) do
            cm:set_plague_component_state(f, key, blessing and 'BLESSED' or 'UNLOCKED', true)
        end
        verify(function()
            local pending, count = symptoms(env.faction(), blessing)
            if count ~= total or #pending > 0 then return false, '仍有未确认的症状，请刷新检查' end
            return true, '已' .. action .. ' ' .. #locked .. ' 项普通症状'
        end)
    end

    -- Only replenish existing, entitled entries up to their current capacity.
    -- Never register or resize a vanilla entry or touch a trainer RoR clone.
    local function stock(f, pool, entries, allowed)
        local plans, eligible, missing, seen = {}, 0, 0, {}
        for _, u in ipairs(pool.units) do
            local entry = entries[u.id]
            if entry and not entry.duplicate and entry.max > 0 and entry.count >= 0 and not seen[u.id]
                and (not u.faction or u.faction == f:name())
                and (not u.subculture or u.subculture == f:subculture())
                and (not u.tech or (f.has_technology and f:has_technology(u.tech)))
                and (pool.id ~= 'wh3_dlc25_nur_tamurkhan_chieftains_pool' or allowed[u.id])
                and env.owned(u) then
                eligible, seen[u.id] = eligible + 1, true
                if entry.count < entry.max then
                    plans[#plans+1] = {id=u.id, delta=entry.max-entry.count, target=entry.max}
                    missing = missing + entry.max-entry.count
                end
            end
        end
        return plans, eligible, missing
    end
    local function replenish(f, pool)
        assert(pool and pool.owners[f:name()], '当前派系没有此兵池')
        assert(not env.syncing(), '请等待精英兵池同步完成')
        local allowed = {}
        if f:name() == TAMURKHAN then allowed = select(2, chieftains(f)) end
        local plans, _, missing = stock(f, pool, env.entries(), allowed)
        assert(#plans > 0, '本兵池已满或尚未开放')
        for _, plan in ipairs(plans) do
            cm:add_units_to_faction_mercenary_pool(f:command_queue_index(), plan.id, plan.delta)
        end
        verify(function()
            local entries, confirmed = env.entries(), 0
            for _, plan in ipairs(plans) do
                local e = entries[plan.id]
                if e and not e.duplicate and e.count >= plan.target then confirmed = confirmed + 1 end
            end
            if confirmed ~= #plans then return false, '库存回读通过 ' .. confirmed .. '/' .. #plans .. ' 种，请刷新' end
            return true, pool.label .. '已补充 ' .. missing .. ' 队'
        end)
    end

    local corruptions = {
        nur='nurgle', kho='khorne', tze='tzeentch', sla='slaanesh', skv='skaven',
        chs='chaos', dae='chaos', bst='chaos', nor='chaos', chd='chaos',
        vmp='vampiric', cst='vampiric', nag='vampiric',
        wh2_main_def_cult_of_pleasure='slaanesh',
        wh2_dlc09_tmb_followers_of_nagash='vampiric',
        wh3_dlc20_chs_festus='nurgle', wh3_dlc29_chs_host_of_the_triplets='nurgle',
        wh3_dlc20_chs_azazel='slaanesh', wh3_dlc20_chs_valkia='khorne', wh3_dlc20_chs_vilitch='tzeentch',
        wh3_dlc20_chs_sigvald='slaanesh',
    }
    local corruption_names = {nurgle='纳垢', khorne='恐虐', tzeentch='奸奇', slaanesh='色孽',
        skaven='斯卡文', chaos='混沌', vampiric='吸血鬼'}
    local function target_defs(info)
        local result = {}
        if info.race == 'ogr' then
            result.meat = {id='wh3_main_ogr_meat', label='所选军队肉食', army=true, factor='events', default=1000}
        elseif info.key == 'wh3_dlc27_sla_masque_of_slaanesh' then
            result.tempo = {id='wh3_dlc27_sla_tempo', label='所选军队节奏', army=true, max=3700,
                factor='wh3_dlc27_slaanesh_tempo_army_stance', default=3700}
        elseif info.race == 'chd' then
            result.labour = {id='wh3_dlc23_chd_labour', label='所选行省苦工', factor='other', default=1000}
        elseif info.race == 'vmp' then
            result.corpses = {id='wh3_dlc29_vmp_corpses', label='所选行省尸体', factor='hidden', default=10000, persistent=true}
        end
        local corruption = corruptions[info.key] or corruptions[info.race]
        if corruption then
            result.corruption = {id='wh3_main_corruption_' .. corruption, label='行省' .. corruption_names[corruption] .. '腐蚀',
                corruption=true, max=100, default=100}
        end
        for _, def in pairs(result) do def.min, def.max = 0, def.max or 2147483647 end
        return result
    end
    -- Never create a persistent province manager by merely inspecting a page.
    local function resolve(f, def, key, write)
        local manager, label, province, identity = nil, nil, nil, key
        if def.army then
            local ch = key and cm:get_character_by_cqi(key)
            assert(valid(ch) and valid(ch:faction()) and ch:faction():name() == f:name()
                and not (ch.is_wounded and ch:is_wounded()) and ch:has_military_force(), '请选中自己的在役军队')
            local force = ch:military_force()
            assert(valid(force) and not (force.is_armed_citizenry and force:is_armed_citizenry()), '请选择野战军队')
            if force.faction then assert(valid(force:faction()) and force:faction():name() == f:name(), '请选择我方军队') end
            if force.command_queue_index then identity = key .. '/' .. force:command_queue_index() end
            manager = force:pooled_resource_manager()
            label = ch.get_forename and localised(ch:get_forename(), nil) or '军队 #' .. key
        else
            local reg = key and cm:get_region(key)
            assert(valid(reg) and not (reg.is_abandoned and reg:is_abandoned()) and valid(reg:owning_faction())
                and reg:owning_faction():name() == f:name(), '请选中自己的城镇')
            label = localised('regions_onscreen_' .. key, '已选中己方城镇')
            if def.persistent then
                assert(cm.get_or_create_faction_province_persistent_pooled_resource_manager, '当前战役缺少尸体接口')
                if not write then return nil, label, nil, identity end
                manager = cm:get_or_create_faction_province_persistent_pooled_resource_manager(f, reg:province())
            elseif def.corruption then
                province, manager = reg:province_name(), reg:province():pooled_resource_manager()
                assert(province and province ~= '' and cm.change_corruption_in_province_by, '行省腐蚀接口不可用')
            else
                manager = reg:faction_province():pooled_resource_manager()
            end
        end
        local r = valid(manager) and manager:resource(def.id)
        assert(valid(r), '目标没有此资源')
        return r, label, province, identity
    end
    local function selection(def)
        if def.army then return env.model.selected_cqi end
        return env.region()
    end
    local function target_row(f, id, def)
        local key = selection(def)
        local ok, r, name, _, identity = pcall(resolve, f, def, key, false)
        local row = {id=id, label=def.label, enabled=ok, expected=identity, button='设置', max=def.max,
            hint=def.army and '请先选中己方军队' or '请先选中己方城镇', default=def.default}
        if not ok then
            if key then row.hint = '请选择拥有此资源的己方目标' end
        else
            if r then
                local _, hi = limits(r, def)
                row.max, row.default = hi, math.min(hi, def.default)
                row.hint = name .. ' · 当前 ' .. r:value()
            else row.hint = name .. ' · 设置行省总数' end
        end
        if def.corruption then row.tip = '作用于该城镇所在的整个行省，共有行省也会影响同省其他势力。' end
        return row
    end
    local function modify(f, def, raw, expected)
        local key = selection(def)
        assert(key and expected and (def.army or expected == key), '选中目标已变化，请刷新后重试')
        local target = integer(raw, 0, def.max)
        local r, _, province, identity = resolve(f, def, key, true)
        assert(identity == expected, '选中目标已变化，请刷新后重试')
        integer(target, limits(r, def))
        local before = r:value()
        if before == target then env.message('已是目标值'); return end
        if def.corruption then
            cm:change_corruption_in_province_by(province, def.id, target - before, 'post_battle_corruption_swing')
        else
            cm:pooled_resource_factor_transaction(r, def.factor, target - before)
        end
        verify(function()
            local current_resource, _, _, actual = resolve(env.faction(), def, key, true)
            assert(actual == identity, '目标军队已改变，无法确认上次修改')
            local current = current_resource:value()
            if current ~= target then return false, def.label .. '未达到目标，实际 ' .. current end
            return true, def.label .. '：' .. before .. ' → ' .. current
        end)
    end
    local function plague_race(info)
        return info.race == 'nur' or info.key == FESTUS
    end
    function api.populate(f, info)
        local allowed = {}
        if info.key == TAMURKHAN then
            local ok, rows, units, ready = pcall(chieftains, f)
            if ok then
                info.chiefs, allowed, info.chief_ready = rows, units, ready
            else info.chief_error = true end
        end
        if plague_race(info) then
            local ok, locked, total = pcall(symptoms, f)
            if ok and total > 0 then
                add(info, {id='symptoms', label='普通瘟疫症状', hint='已解锁 ' .. (total - #locked) .. ' / ' .. total,
                    enabled=#locked > 0, button=#locked > 0 and '全部解锁' or '已解锁',
                    tip='一次性解锁本派系尚未获得的普通症状，保留突变和原版祝福。'})
                local can_read, pending, open = pcall(symptoms, f, true)
                if can_read and open > 0 then
                    add(info, {id='bless', label='祝福已解锁的症状', hint='已祝福 ' .. (open - #pending) .. ' / ' .. open,
                        enabled=#pending > 0, button=#pending > 0 and '全部祝福' or '已祝福',
                        tip='祝福当前已解锁的普通症状。使用或洗牌后按原版规则消耗和重置。'})
                end
            end
        end
        local targets = target_defs(info)
        for _, id in ipairs({'meat', 'tempo', 'labour', 'corpses', 'corruption'}) do
            if targets[id] then add(info, target_row(f, id, targets[id])) end
        end
        local pool_ok, entries
        for i, pool in ipairs(data.faction_pools or {}) do
            if pool.owners[info.key] then
                if pool_ok == nil then pool_ok, entries = pcall(env.entries) end
                if pool_ok then
                    local _, eligible, missing = stock(f, pool, entries, allowed)
                    local pending = env.syncing()
                    local hint = '暂无可用兵种'
                    if pending then hint = '等待精英库存同步'
                    elseif eligible > 0 then hint = eligible .. ' 种开放 · 缺 ' .. missing .. ' 队' end
                    add(info, {id='pool_' .. i, label=pool.label, hint=hint, enabled=missing > 0 and not pending,
                        button=missing == 0 and eligible > 0 and '已满' or '补满库存',
                        tip='按当前招募池已有的可用容量补足库存，原版招募条件和费用继续生效。'})
                end
            end
        end
    end
    function api.act(f, info, id, raw, expected)
        if info.key == TAMURKHAN and (id == 'chiefs' or id:match('^chief_%d+$')) then
            advance(f, id, expected)
        elseif (id == 'symptoms' or id == 'bless') and plague_race(info) then
            change_symptoms(f, id == 'bless')
        elseif id:match('^pool_%d+$') then
            replenish(f, data.faction_pools[tonumber(id:match('(%d+)$'))])
        else
            local def = assert(target_defs(info)[id], '此操作不属于当前派系')
            modify(f, def, raw, expected)
        end
    end
    return api
end
