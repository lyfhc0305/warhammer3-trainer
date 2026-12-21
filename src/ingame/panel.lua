-- Campaign panel: model, commands and read-back. The UI lives in kit.lua and
-- views.lua, which build_ingame.py concatenates ahead of this file together
-- with CATALOG, STRATEGIC and UI_FONTS.
local PREFIX = 'wh3pt_'
-- UI identifiers have ASCII prefixes; keep byte slicing independent of the
-- native UTF-8 implementation and preserve localized suffixes intact.
local substring = string.sub_lua or string.sub
local definitions, command_defs, draft, cmd_draft, favourites, controls = {}, {}, {}, {}, {}, {}
-- Model state the views read: busy while a read-back is pending, the selected
-- character, the native recruitment pool and the status line.
local M = {busy = false, selected_cqi = nil, full_map = false, full_map_pending = false,
    native_enabled = false, native_selected = {}, native_excluded = {},
    native_syncing = false, native_ready = {}, status = '就绪：仅作用于当前玩家势力', status_error = false}
local faction_name
local render, create_ui, set_native_recruitment, reset_player_context, elite_tabs, views
local player_epoch = 0
local manual_battle
local target_actions
local mortarch_actions
local auto_upgrade
local auto_skills
local income_actions
local resource_interface
local extra = {}
local COMMANDS = {
    {id='treasury', label='国库资金注入', short='国库注入', unit='金', default=50000, step=10000, max=10000000, integer=true, btn='注入', hint='向国库追加资金'},
    {id='move_all', label='全军行动力恢复', short='全军行动力', unit='', default=1, step=1, max=1, integer=true, toggle=true, btn='恢复', hint='补满全部军队移动力'},
    {id='move_selected', label='选中角色行动力恢复', short='选中角色行动力', unit='', default=1, step=1, max=1, integer=true, toggle=true, btn='恢复', hint='补满选中领主或英雄'},
    {id='teleport', label='点选目标传送', short='点选目标传送', unit='', default=1, step=1, max=1, integer=true, toggle=true, btn='开关', hint='选中军队后点目标城镇或军队传送'},
    {id='teleport_camera', label='镜头中心传送', short='镜头中心传送', unit='', default=1, step=1, max=1, integer=true, toggle=true, btn='传送', hint='将选中军队或英雄传至当前镜头中心'},
    {id='xp_selected', label='选中角色注入经验', short='选中角色经验', unit='XP', default=10000, step=5000, max=500000, integer=true, btn='注入', hint='为选中角色加经验'},
    {id='xp_all', label='全军将领注入经验', short='全军将领经验', unit='XP', default=10000, step=5000, max=500000, integer=true, btn='注入', hint='为在役将领加经验'},
    {id='unit_rank', label='全军兵牌等级', short='全军兵牌等级', unit='级', min=0, default=9, step=1, max=9, integer=true, btn='设置', hint='含精英，排除领主/英雄'},
    {id='points_per_rank', label='每级技能点', short='每级技能点', unit='点', default=1, min=1, step=1, max=10, integer=true, btn='设置', hint='我方领主和英雄每级共得 1～10 点，含原版 1 点'},
    {id='skill_points', label='选中角色技能点', short='选中角色技能点', unit='点', default=10, min=0, step=1, max=99, integer=true, btn='设置', hint='设置选中角色可用技能点'},
    {id='auto_skills', label='自动加点', short='自动加点', unit='', default=1, step=1, max=1, integer=true, toggle=true, btn='开关', hint='回合开始和升级时自动加点，多选一技能留给你'},
    {id='mortarchs', label='死亡统帅无条件收服', short='死亡统帅无条件收服', unit='', default=1, step=1, max=1, integer=true, toggle=true, btn='开关', hint='免前置和费用，原生页面收服'},
    {id='mortarch_buildings', label='收服关联建筑解锁', short='收服关联建筑解锁', unit='', default=1, step=1, max=1, integer=true, toggle=true, btn='解锁', hint='莱弥亚/血骑士，仍需正常建造'},
    {id='auto_upgrade', label='建筑自动升级', short='建筑自动升级', unit='金', min=0, default=0, step=1000, max=10000000, integer=true, switch_input=true, btn='开关', hint='留存底线，单线建筑自动升级'},
    {id='full_map', label='地图全开', short='地图全开', unit='', default=1, step=1, max=1, integer=true, toggle=true, btn='开关', hint='清除战役地图的战争迷雾，关闭后恢复正常视野'},

    {id='settlement_level', label='城镇主城等级', short='城镇主城等级', unit='级', min=1, default=5, step=1, max=5, integer=true, btn='设置', hint='设置选中我方城镇，填低值会降级'},
    {id='province_growth_add', label='行省发展点数注入', short='行省发展点', unit='点', min=1, default=5, step=1, max=50, integer=true, btn='注入', hint='为选中城镇行省加人口点'},
    {id='province_purify', label='行省腐蚀清零', short='行省腐蚀清零', unit='', default=1, step=1, max=1, integer=true, toggle=true, btn='净化', hint='清除选中我方城镇所在行省全部腐蚀'},
    {id='region_transfer', label='无损接管城镇或废墟', short='接管城镇/废墟', unit='', default=1, step=1, max=1, integer=true, toggle=true, btn='接管', hint='将选中的他国城镇或废墟归入我方'},
    {id='heal_army', label='全军兵牌瞬间满血', short='全军瞬间满血', unit='', default=1, step=1, max=1, integer=true, toggle=true, btn='回满', hint='将选中我方军队全部兵牌恢复满编'},
    {id='revive_wounded', label='伤兵领主英雄立即苏醒', short='伤兵立即苏醒', unit='', default=1, step=1, max=1, integer=true, toggle=true, btn='唤醒', hint='立即唤醒我方全部养伤中的领主与英雄'},
    {id='respec_skills', label='选中角色技能一键洗点', short='选中角色洗点', unit='', default=1, step=1, max=1, integer=true, toggle=true, btn='洗点', hint='退还选中角色全部已投非背景技能点'},
    {id='clean_traits', label='选中角色清除负面特性', short='清除负面特性', unit='', default=1, step=1, max=1, integer=true, toggle=true, btn='净化', hint='移除选中角色战败与拖沓等负面特性'},
    {id='diplo_peace', label='强制缔结和平', short='强制缔结和平', unit='', default=1, step=1, max=1, integer=true, toggle=true, btn='停战', hint='与选中的目标派系立即停战言和'},
    {id='diplo_trade', label='强制建立贸易协定', short='强制建立贸易', unit='', default=1, step=1, max=1, integer=true, toggle=true, btn='通商', hint='与选中的非交战目标派系建立贸易协定'},
    {id='diplo_vassal', label='强制纳为附庸', short='强制纳为附庸', unit='', default=1, step=1, max=1, integer=true, toggle=true, btn='附庸', hint='将选中的目标派系强制纳为我方附庸'},
    {id='diplo_confed', label='强制合邦吞并', short='强制合邦吞并', unit='', default=1, step=1, max=1, integer=true, toggle=true, btn='合邦', hint='将选中的目标派系直接合邦并入我方'},
    {id='preset_campaign', label='一键战役发育预设', short='战役发育预设', unit='', default=1, step=1, max=1, integer=true, toggle=true, preset=true, btn='启用', hint='秩序/发展/补员/移速/科研/建造'},
    {id='preset_battle', label='一键精锐战斗预设', short='精锐战斗预设', unit='', default=1, step=1, max=1, integer=true, toggle=true, preset=true, btn='启用', hint='特保/远抗/攻防/伤害/弹药/不溃'},
}

local CAMPAIGN_PRESET = {
    {'order', 50}, {'movement', 100}, {'diplomacy', 50}, {'recruitment', 10},
    {'upkeep', 50}, {'agent_player', 100}, {'growth', 500}, {'construction', 500},
    {'research', 3000}, {'foreign_replenishment', 100}, {'replenishment_cap', 100}, {'attrition', 1},
}

local BATTLE_PRESET = {
    {'ward', 33}, {'missile_resistance', 33}, {'attack', 50}, {'defence', 50},
    {'weapon', 50}, {'missile_damage', 50}, {'ammunition', 100}, {'armour', 100},
    {'reload', 100}, {'vigour', 1}, {'unbreakable', 1},
}

-- Features sit where they act, so nobody has to guess the page. A section is its
-- title followed by catalog or command ids; a test keeps this list complete.
local PAGES = {
    {name='总览', title='总览'},
    {name='阵营专属', short='阵营', title='阵营专属'},
    {name='内政', title='内政与经济', sections={
        {'资金与收入', 'treasury', 'income', 'upkeep'},
        {'建设与科技', 'growth', 'construction', 'auto_upgrade', 'research'},
        {'地图、秩序与外交', 'full_map', 'order', 'diplomacy'},
        {'城镇与行省', 'siege_supplies', 'settlement_level', 'province_growth_add', 'province_purify', 'region_transfer'},
        {'快捷外交干预', 'diplo_peace', 'diplo_trade', 'diplo_vassal', 'diplo_confed'},
    }},
    {name='军队', title='军队与将领', sections={
        {'行军', 'move_all', 'move_selected', 'teleport', 'teleport_camera', 'movement', 'attrition'},
        {'招募与补员', 'heal_army', 'recruitment', 'recruit_time', 'foreign_replenishment', 'replenishment_cap', 'unit_rank'},
        {'将领与英雄', 'xp_selected', 'xp_all', 'points_per_rank', 'skill_points', 'respec_skills', 'clean_traits', 'revive_wounded', 'auto_skills', 'agent_player'},
        {'阵营专属', 'mortarchs', 'mortarch_buildings'},
    }},
    {name='战斗', title='手动战斗加成', sections={
        {'恢复', 'healing', 'revive', 'ammo'},
        {'魔法与技能', 'battle_magic', 'battle_cooldown', 'army_refresh'},
        {'敌方', 'battle_silence'},
        {'指挥', 'battle_general'},
        {'特性', 'vigour', 'unbreakable', 'vanguard', 'chainsword'},
        {'进攻', 'attack', 'weapon', 'missile_damage', 'range', 'reload', 'ammunition'},
        {'防御', 'defence', 'armour', 'ward', 'missile_resistance', 'barrier', 'health'},
        {'机动', 'speed', 'mass'},
    }},
    {name='特殊Buff', short='Buff', title='特殊 Buff · 仅玩家'},
    {name='精英', title='精英部队招募'},
    {name='神器', title='全派系紫装与神器'},
}
for _, page in ipairs(PAGES) do PAGES[page.name] = page end

local function faction()
    if cm:is_multiplayer() then error('内置修改器仅支持单人战役') end
    local name = cm:get_local_faction_name(true)
    if not name or name == '' then error('尚未进入玩家战役') end
    local f = cm:get_faction(name)
    if not f or f:is_null_interface() or not f:is_human() then error('玩家势力不可用') end
    if faction_name ~= name then
        faction_name = name
        if reset_player_context then reset_player_context() end
    end
    return f
end

-- Cancel delayed work from an old player/campaign before it can use new state.
local function player_callback(fn, delay)
    local expected_name, expected_epoch = faction_name, player_epoch
    cm:callback(function()
        if cm:is_multiplayer() or expected_name ~= cm:get_local_faction_name(true)
            or expected_epoch ~= player_epoch then return end
        fn()
    end, delay)
end

local function setting(id, field)
    return PREFIX .. faction_name .. '_' .. id .. '_' .. field
end

-- Drafts the model changes must reach any input still on screen, or the next
-- render's capture writes the old text back over them.
local function set_draft(id, value)
    draft[id] = tostring(value)
    cm:clear_saved_value(setting(id, 'profile_input'))
    if views then views.sync_input(id) end
end

local function validate(def, raw)
    local n = tonumber(raw)
    if not n or not (n >= (def.min or 0) and n <= def.max) then
        error(def.label .. '：请输入 ' .. (def.min or 0) .. '～' .. def.max .. ' 的数值')
    end
    if def.integer and n % 1 ~= 0 then error(def.label .. '：必须是整数') end
    if def.choices and n < 1 then error('请选择有效档位') end
    return n
end

local function effect_spec(def, value)
    if def.effects then return def.effects[value], 1 end
    return def.effect, value * def.sign
end

-- Resolve a fixed native bar only for the human faction currently in this
-- campaign. Never save its key in a preset or carry it into a different save.
function extra.bundle_additions(def, name)
    local bar = def.charge_by_faction and def.charge_by_faction[name]
    if def.early_passives and not bar then
        local f = faction()
        bar = f.subculture and def.early_passives[f:subculture()]
    end
    if not bar then return def.also or {} end
    local rows = {{effect=bar, scope=def.scope, amount=1}}
    for _, row in ipairs(def.also or {}) do rows[#rows+1] = row end
    return rows
end

-- Read model state, never turn saved UI preferences into a success indicator.
local function read_model(def, bundle_map)
    local bundle = bundle_map and bundle_map[PREFIX .. def.id]
    if not bundle and not bundle_map then
        local list = faction():effect_bundles()
        for i = 0, list:num_items() - 1 do
            local item = list:item_at(i)
            if item:key() == PREFIX .. def.id then bundle = item; break end
        end
    end
    if bundle then
        local effects, values = bundle:effects(), {}
        for j = 0, effects:num_items() - 1 do
            local e = effects:item_at(j)
            values[e:key() .. '|' .. e:scope()] = e:value()
        end
        if def.effects then
            for index, key in ipairs(def.effects) do
                local value = values[key .. '|' .. def.scope]
                if value and math.abs(value - 1) < 0.001 then return true, index end
            end
        else
            local value = values[def.effect .. '|' .. def.scope]
            -- Check every component, including independent use and charge modifiers.
            for _, row in ipairs(extra.bundle_additions(def, faction_name)) do
                if value and values[row.effect .. '|' .. row.scope] ~= (row.amount or value) then value = nil end
            end
            if value then return true, value / def.sign end
        end
        error(def.label .. '：已存在效果包，但数据无法识别')
    end
    return false, nil
end

local function read(def, bundle_map)
    if def.income then return income_actions.read() end
    if def.manual_battle then return manual_battle.read(def) end
    return read_model(def, bundle_map)
end

local function active_items(states)
    local items = {}
    local ok_f, f = pcall(faction)
    if not ok_f then return items end
    local bundle_map = {}
    local ok_b, list = pcall(function() return f:effect_bundles() end)
    if ok_b and list then
        for i = 0, list:num_items() - 1 do
            local b = list:item_at(i)
            bundle_map[b:key()] = b
        end
    else
        bundle_map = nil
    end
    for _, def in ipairs(CATALOG) do
        local ok, active, actual = pcall(read, def, bundle_map)
        if states then states[def.id] = {ok, active, actual} end
        if ok and active then
            local val_str = def.toggle and '保持生效'
                or (tostring(def.choices and def.choices[actual] or actual) .. def.unit)
            items[#items + 1] = {def = def, actual = actual, text = (def.manual_battle and '手动战斗 · ' or '') .. val_str}
        end
    end
    if extra.faction and extra.faction.count() > 0 then
        items[#items+1] = {def={id='faction_special', label='阵营专属'}, text=extra.faction.count() .. ' 项'}
    end
    if extra.buffs and extra.buffs.count() > 0 then
        items[#items+1] = {def={id='buffs', label='特殊 Buff'}, text=extra.buffs.count() .. ' 项已选'}
    end
    if M.native_enabled then
        items[#items + 1] = {def = {id = 'native_ror', label = '原生精英无限招募'}, text = '无限招募'}
    end
    if M.full_map or M.full_map_pending then
        items[#items + 1] = {def = command_defs.full_map, pending = M.full_map_pending,
            text = M.full_map_pending and (M.full_map and '开启待重试' or '关闭待重试') or '已请求关闭迷雾'}
    end
    if auto_upgrade and auto_upgrade.enabled() then
        local res = auto_upgrade.reserve()
        items[#items + 1] = {def = command_defs.auto_upgrade, text = res > 0 and ('留存 ' .. tostring(res) .. '金') or '保持生效'}
    end
    if auto_skills and auto_skills.per_rank() > 1 then
        items[#items + 1] = {def = command_defs.points_per_rank, text = '每级 ' .. auto_skills.per_rank() .. ' 点'}
    end
    if auto_skills and auto_skills.enabled() then
        items[#items + 1] = {def = command_defs.auto_skills, text = '保持生效'}
    end
    if mortarch_actions and mortarch_actions.supported() and mortarch_actions.enabled() then
        items[#items + 1] = {def = command_defs.mortarchs, text = '保持生效'}
    end
    if extra.teleport and extra.teleport.enabled() then
        items[#items + 1] = {def = command_defs.teleport, text = '待选目标'}
    end
    return items
end

local function message(text, is_error)
    M.status, M.status_error = text, is_error and true or false
    if views then views.show_status() end
end

-- The usual read-back takes about 0.1 s, too short to read, so the status line
-- only changes once a wait has lasted long enough to need explaining. Runs on
-- real time: campaign time stops in the dialogs that make a wait long.
local function note_wait(text)
    local note = {}
    M.wait_note = note
    views.later(300, function()
        if M.busy and M.wait_note == note then pcall(message, text) end
    end)
end

-- Keep the footer readable: drop the chunk/line prefix and traceback (the full
-- error still goes to the mod log).
local function short_error(err)
    local text = tostring(err)
    local ok, cleaned = pcall(function()
        local first = string.match(text, '^([^\n]*)') or text
        return string.match(first, '^.-:%d+: (.+)$') or first
    end)
    return (ok and type(cleaned) == 'string' and cleaned ~= '') and cleaned or text
end

local function guarded(fn)
    local ok, err = xpcall(fn, debug.traceback)
    if not ok then
        local logger = type(ModLog) == 'function' and ModLog or out
        logger('[WH3PT] ' .. tostring(err))
        pcall(message, '失败：' .. short_error(err), true)
    end
    return ok
end

-- A battle empties lua_mod_log.txt and an engine crash takes it along, so features that
-- must be diagnosed afterwards keep their own file in the game folder: one line per
-- step, closed right away. A file past its limit is started over.
local function file_journal(name, limit)
    extra.journals = extra.journals or {}
    if extra.journals[name] then return extra.journals[name] end
    local checked, written = false, 0
    local fn = function(step, ...)
        local fields, n = {...}, select('#', ...)
        pcall(function()
            local parts = {os.date('%Y-%m-%d %H:%M:%S'), string.format('%.3f', os.clock()), step}
            for i = 1, n do parts[#parts + 1] = tostring(fields[i]) end
            local line = table.concat(parts, '\t') .. '\n'
            local how = 'a'
            if not checked then
                checked = true
                local old = io.open(name, 'r')
                if old then
                    local size = old:seek('end') or 0
                    old:close()
                    if size > limit then how = 'w' else written = size end
                end
            elseif written > 0 and written + #line > limit then
                how = 'w'
                written = 0
            end
            local file = io.open(name, how)
            if file then
                file:write(line)
                file:close()
                written = written + #line
            end
        end)
    end
    extra.journals[name] = fn
    return fn
end
-- Elite recruitment has crashed the game inside the engine, where neither guarded nor
-- lua_mod_log.txt sees it; the last line names the step that was running.
local elite_trace = file_journal('wh3pt_elite.log', 2 * 1024 * 1024)

local function apply_model_bundle(f, def, value)
    cm:remove_effect_bundle(PREFIX .. def.id, faction_name)
    local b = cm:create_new_custom_effect_bundle(PREFIX .. def.id)
    if not b or b:is_null_interface() then error('缺少内置效果定义：' .. def.id) end
    local key, amount = effect_spec(def, value)
    if not b:add_effect(key, def.scope, amount) then error('游戏拒绝此效果：' .. key) end
    for _, row in ipairs(extra.bundle_additions(def, f:name())) do
        if not b:add_effect(row.effect, row.scope, row.amount or amount) then error('游戏拒绝此效果：' .. row.effect) end
    end
    b:set_duration(0)
    cm:apply_custom_effect_bundle_to_faction(b, f)
end

manual_battle = create_manual_battle({catalog=CATALOG, buffs=function() return extra.buffs end, faction=faction, setting=setting,
    validate=validate, read_model=read_model, apply_model=apply_model_bundle, guard=guarded})
-- Native pooled-resource income labels are event-driven. A custom effect
-- bundle does not emit their building/movement events, so rebind their own
-- native contexts after model validation. Never substitute calculated text.
local function refresh_native_income_ui()
    local income_logger = ModLog or out
    if type(find_uicomponent) ~= 'function' then return end
    local holder = find_uicomponent(core:get_ui_root(), 'resources_bar_holder')
    if not holder then return end
    local refreshed = 0
    local function visit(u, depth)
        if depth > 16 then return end
        local id = u:Id()
        if id == 'dy_income' or id == 'dy_projection' then
            local ok, err = pcall(function()
                local context_id = u:GetContextObjectId('CcoCampaignPooledResource')
                if not context_id or context_id == '' then return end
                local context = u:GetContextObject('CcoCampaignPooledResource')
                if not context then return end
                local key = context:Call('Key()')
                if type(key) ~= 'string' or key == '' then return end
                local before = u:GetStateText()
                u:SetContextObject(context)
                u:Layout()
                refreshed = refreshed + 1
                income_logger('[WH3PT income UI] ' .. key .. ': ' .. tostring(before) .. ' -> ' .. tostring(u:GetStateText()))
            end)
            if not ok then income_logger('[WH3PT income UI] refresh: ' .. tostring(err)) end
        end
        for i=0,u:ChildCount()-1 do visit(UIComponent(u:Find(i)),depth+1) end
    end
    visit(holder,0)
    if refreshed > 0 then income_logger('[WH3PT income UI] refreshed=' .. refreshed) end
end

local function pre_battle_open()
    local ok_pb, active = pcall(function()
        return cm.model and cm:model():pending_battle():is_active()
    end)
    if ok_pb and active == true then return true end
    local ok_ui, vis = pcall(function()
        local root_ui = core:get_ui_root()
        if not root_ui then return false end
        if type(find_uicomponent) == 'function' then
            local u = find_uicomponent(root_ui, 'popup_pre_battle')
            return u and u:Visible(true)
        end
        local ptr = root_ui:Find('popup_pre_battle')
        return ptr and UIComponent(ptr):Visible(true)
    end)
    return ok_ui and vis == true
end

income_actions = create_income_actions({faction=faction, guard=guarded, message=message, refresh_ui=refresh_native_income_ui,
    callback=player_callback, paused=pre_battle_open, resources=STRATEGIC.resources, resource=function(def) return resource_interface(def) end})

local function apply_single_bundle(f, def, value)
    if def.income then income_actions.set(value)
    elseif def.manual_battle then manual_battle.set(def, value) else apply_model_bundle(f, def, value) end
end

local function disable_feature(def)
    if def.income then income_actions.set(nil)
    elseif def.manual_battle then manual_battle.set(def, nil)
    else cm:remove_effect_bundle(PREFIX .. def.id, faction_name) end
end

local function apply(id, enabled, raw)
    if M.busy then error('请等待上一次操作回读完成') end
    local def = assert(definitions[id], '未知功能')
    local value = enabled and validate(def, raw) or nil
    local f = faction()
    if enabled and (id == 'healing' or id == 'revive') then
        local other = id == 'healing' and 'revive' or 'healing'
        if read(definitions[other]) then error('请先关闭另一项回血能力，避免叠加回血') end
    end
    if enabled then
        apply_single_bundle(f, def, value)
    else
        disable_feature(def)
    end
    if def.manual_battle then
        -- Pre-battle dialogs pause campaign timers. Preferences have already
        -- been written synchronously; waiting for cm:callback here freezes UI.
        local active, actual = read(def)
        if active ~= enabled or (enabled and actual ~= value) then error('手动战斗设置回读不一致') end
        if enabled then set_draft(id, value) end
        message(def.label .. (enabled and '：已保存，仅手动战斗生效' or '：已关闭'))
        if render then guarded(render) end
        return
    end
    M.busy = true
    note_wait('等待游戏回读……')
    local function finish_apply()
        if def.income and income_actions.pending() then
            player_callback(finish_apply, 0.2)
            return
        end
        M.busy = false
        guarded(function()
            if def.income and income_actions.failure() then error(income_actions.failure()) end
            local active, actual = read(def)
            if active ~= enabled or (enabled and math.abs(actual - value) > 0.001) then
                error('效果包回读不一致，请刷新；未确认生效')
            end
            if enabled then
                set_draft(id, value)
                cm:set_saved_value(setting(id, 'value'), value)
            end
            message(def.label .. (enabled and (def.income and '：已应用，实际增幅以顶栏预测为准' or def.manual_battle and '：已保存，仅手动战斗生效' or '：已生效') or '：已关闭'))
        end)
        if render then guarded(render) end
    end
    if pre_battle_open() then finish_apply() else player_callback(finish_apply, 0.1) end
end

local function apply_preset(pairs_list, title, offer_undo)
    if M.busy then error('请等待上一次操作回读完成') end
    local f = faction()
    local targets, all_manual = {}, true
    local before = {features = {}, preset = {}}
    for _, item in ipairs(pairs_list) do
        local def = definitions[item[1]]
        if def then
            local val = validate(def, item[2])
            if offer_undo then
                local active, actual = read(def)
                if not active or math.abs(actual - val) > 0.001 then
                    before.preset[def.id] = val
                    if active then before.features[def.id] = actual end
                end
            end
            all_manual = all_manual and def.manual_battle == true
            targets[#targets + 1] = {def = def, val = val}
        end
    end
    if offer_undo then offer_undo(title, before) end
    for _, t in ipairs(targets) do apply_single_bundle(f, t.def, t.val) end
    M.busy = true
    note_wait('正在应用' .. title .. '……')
    local function finish()
        M.busy = false
        guarded(function()
            for _, t in ipairs(targets) do
                local active, actual = read(t.def)
                if not active or math.abs(actual - t.val) > 0.001 then
                    error(t.def.label .. '：预设回读不一致')
                end
                set_draft(t.def.id, t.val)
                cm:set_saved_value(setting(t.def.id, 'value'), t.val)
            end
            message(title .. '已设置；部队加成仅手动战斗（' .. #targets .. ' 项）')
        end)
        if render then guarded(render) end
    end
    if all_manual or pre_battle_open() then finish() else player_callback(finish, 0.1) end
end

-- Use the display switch only. Region discovery and cutscene snapshots belong to the game.
local function apply_full_map(enabled)
    local ok, result = pcall(function() return cm:show_shroud(not enabled) end)
    if not ok or result == false then
        error('无法切换战争迷雾：' .. tostring(result))
    end
end

-- Keep the saved preference separate from the last attempt to apply it.
-- There is no shroud readback. A successful call can only confirm the request.
local function set_full_map(enabled)
    if M.full_map == enabled and not M.full_map_pending then return false end
    local key = setting('full_map', 'enabled')
    local previous = cm:get_saved_value(key)
    apply_full_map(enabled)
    if previous ~= enabled then
        local ok, saved = pcall(function()
            return cm:set_saved_value(key, enabled) ~= false and cm:get_saved_value(key) == enabled
        end)
        if not ok or not saved then
            local restored = pcall(function()
                if cm:get_saved_value(key) ~= previous then
                    if previous == nil then cm:clear_saved_value(key) else cm:set_saved_value(key, previous) end
                    assert(cm:get_saved_value(key) == previous)
                end
            end)
            local reverted = pcall(apply_full_map, M.full_map)
            M.full_map_pending = not (restored and reverted)
            error(M.full_map_pending and '地图设置保存失败，恢复待重试' or '地图设置保存失败，已恢复原设置')
        end
    end
    M.full_map, M.full_map_pending = enabled, false
    return true
end

local function reapply_full_map()
    M.full_map_pending = true
    set_full_map(M.full_map)
end

local function clear_all()
    if M.busy then error('请等待上一次操作完成') end
    faction()
    local errs = {}
    local function try_off(fn, ...)
        local ok, err = pcall(fn, ...)
        if not ok then errs[#errs + 1] = tostring(err):gsub('^.-:%d+:%s*', '') end
    end
    if set_native_recruitment then try_off(set_native_recruitment, false, true) end
    if mortarch_actions then try_off(mortarch_actions.toggle, false) end
    if auto_upgrade then try_off(auto_upgrade.toggle, false) end
    try_off(extra.buffs.apply, {})
    try_off(extra.faction.apply, {})
    try_off(extra.towns.ensure)
    if extra.slots then try_off(extra.slots.ensure) end
    if auto_skills then
        try_off(auto_skills.toggle, false)
        try_off(auto_skills.set_per_rank, 1)
        cmd_draft.points_per_rank = '1'
        views.sync_cmd_input('points_per_rank')
    end
    if extra.teleport then try_off(extra.teleport.toggle, false) end
    try_off(set_full_map, false)
    for _, def in ipairs(CATALOG) do try_off(disable_feature, def) end
    M.busy = true
    local function finish_clear()
        if income_actions.pending() then player_callback(finish_clear, 0.2); return end
        M.busy = false
        guarded(function()
            if errs[1] then error(errs[1]) end
            assert(extra.towns.ready(), '小城建筑限制未完成，请重试')
            if extra.slots then assert(extra.slots.ready(), '扩容建筑限制未完成，请重试') end
            if income_actions.failure() then error(income_actions.failure()) end
            for _, def in ipairs(CATALOG) do
                if read(def) then error('仍有加成未移除：' .. def.label) end
            end
            message('面板修改已关闭，安装器模块保持不变')
        end)
        if render then guarded(render) end
    end
    if pre_battle_open() then finish_clear() else player_callback(finish_clear, 0.1) end
end

local function collect_characters(f, prefer_selected)
    local chars = {}
    if not f.character_list then return chars, false end
    local list = f:character_list()
    if not list or not list.num_items then return chars, false end
    local matched_selected = nil
    for i = 0, list:num_items() - 1 do
        local ch = list:item_at(i)
        if ch and (not ch.is_null_interface or not ch:is_null_interface()) then
            local wounded = ch.is_wounded and ch:is_wounded() or false
            local garrison = ch.has_military_force and ch:has_military_force()
                and ch:military_force() and ch:military_force().is_armed_citizenry
                and ch:military_force():is_armed_citizenry() or false
            if not wounded and not garrison and ch.cqi then
                local cqi = ch:cqi()
                chars[#chars + 1] = cqi
                if prefer_selected and M.selected_cqi and cqi == M.selected_cqi then
                    matched_selected = cqi
                end
            end
        end
    end
    if prefer_selected then
        if matched_selected then return {matched_selected}, true end
        return {}, false
    end
    return chars, false
end

local function lookup_str(cqi)
    if cm.char_lookup_str then return cm:char_lookup_str(cqi) end
    return 'character_cqi:' .. tostring(cqi)
end

-- Strategic actions use live faction/army interfaces and confirm model changes.
local function strategic_name(def)
    if def.runtime then return def.label end
    if not def.mod and def.label and def.label ~= '' then return def.label end
    if effect and effect.get_localised_string then
        local ok, text = pcall(effect.get_localised_string, def.loc)
        if ok and text and text ~= '' and text ~= def.loc then return text end
    end
    return def.label and def.label ~= '' and def.label or def.id
end
-- Mystic sigils are unspent initiative points, not a pooled resource balance.
-- Preserve allocated points and all native sources by adjusting our own bundle.
local function sigil_resource(f, def)
    if not f.points_limit_for_faction_initiative_set then return nil end
    local effect_key = 'wh3_dlc29_effect_initiative_set_point_increase_black_pyramid'
    local function integer(n) return type(n) == 'number' and n - n == 0 and n == math.floor(n) end
    local function read()
        local context = wh3pt_faction_context(f)
        local path = 'InitiativeManager().InitiativeSetList()'
        local count = context:Call(path .. '.Size()')
        assert(integer(count) and count >= 0 and count <= 10000, '符印列表读取失败')
        for i = 0, count - 1 do
            local entry = path .. '.At(' .. i .. ')'
            if context:Call(entry .. '.InitiativeSetContext().Key()') == def.id then
                local allocated = context:Call(entry .. '.PointsAllocated()')
                local capacity = f:points_limit_for_faction_initiative_set(def.id)
                assert(integer(allocated) and allocated >= 0 and integer(capacity) and capacity >= 0,
                    '符印数量读取失败')
                return capacity, allocated
            end
        end
        error('当前战役尚未提供黑色金字塔符印数据')
    end
    local function offset()
        local list = f:effect_bundles()
        for i = 0, list:num_items() - 1 do
            local bundle = list:item_at(i)
            if bundle:key() == 'wh3pt_sigils' then
                local effects = bundle:effects()
                for j = 0, effects:num_items() - 1 do
                    local e = effects:item_at(j)
                    if e:key() == effect_key then return e:value() end
                end
            end
        end
        return 0
    end
    local function apply(amount)
        if amount == 0 then
            cm:remove_effect_bundle('wh3pt_sigils', f:name())
            return
        end
        local b = cm:create_new_custom_effect_bundle('wh3pt_sigils')
        assert(b and not b:is_null_interface(), '符印效果包不可用')
        b:set_duration(0)
        assert(b:add_effect(effect_key, 'faction_to_faction_own', amount) ~= false, '符印效果写入失败')
        cm:apply_custom_effect_bundle_to_faction(b, f)
    end
    return {
        value=function() local total, spent = read(); return math.max(0, total - spent) end,
        set_value=function(_, target)
            local total, spent = read()
            local previous = offset()
            apply(previous + spent + target - total)
            return function() apply(previous) end
        end
    }
end
resource_interface = function(def)
    local f = faction()
    if def.faction and def.faction ~= f:name() then return nil end
    if def.race and (not f.subculture or f:subculture():match('_sc_(%a%a%a)_') ~= def.race) then return nil end
    if def.kind == 'sigils' then return sigil_resource(f, def) end
    if def.kind == 'influence' then
        if f.influence and cm.change_influence then return {value=function() return f:influence() end} end
        return nil
    end
    local manager
    if def.region_group then
        local system = cm:model():world():region_group_pooled_resource_managers_system()
        manager = system:get_dynamic_manager_for_region_group_id(def.region_group)
    elseif f.pooled_resource_manager then
        manager = f:pooled_resource_manager()
    end
    if not manager or (manager.is_null_interface and manager:is_null_interface()) then return nil end
    local resource = manager:resource(def.id)
    if resource and not resource:is_null_interface() then return resource end
end
local function regiment_belongs_to_faction(def, f)
    local culture = f.subculture and f:subculture() or ''
    for _, rule in ipairs(def.eligibility or {}) do
        if (not rule.faction or rule.faction == f:name())
            and (not rule.subculture or rule.subculture == culture) then return true end
    end
    return false
end
local function set_resource(index, raw)
    extra.faction.set_resource(index, raw)
end
-- Native recruitment owns army creation, payment, cards and detailed tooltips.
-- Only our isolated main-unit records are modified; vanilla pools remain intact.
local elite = {
    pending = false, revision = 0, waiting = false, announce = false,
    registering = nil, checks = 0, preseeding = false, next_index = 1, attempted = {}, fresh = {},
}
-- Keep the original private roster isolated. The display list later includes
-- live Mod IDs, which must never enter register_empty or the zero-stock loop.
elite.originals = {}
for i, def in ipairs(STRATEGIC.units) do elite.originals[i]=def end
elite.base_count=#elite.originals
function elite.load_catalog()
    -- Keep the shared table object. Views, native tabs and profiles all refer
    -- to it. A second first-tick callback must not append the same rows again.
    local units=STRATEGIC.units
    for i=#units,elite.base_count+1,-1 do units[i]=nil; elite.originals[i]=nil end
    M.preloaded,M.preload_error=0,nil
    local ok,rows=pcall(read_preloaded_elites,STRATEGIC,setting)
    if not ok then
        M.preload_error=tostring(rows):gsub('^.-:%d+:%s*','')
        elite_trace('preload fallback',M.preload_error)
        return
    end
    for _,def in ipairs(rows) do
        def.index=#units+1
        units[def.index],elite.originals[def.index]=def,def
    end
    elite.original_keys = {}
    for _, def in ipairs(elite.originals) do elite.original_keys[def.native_key] = true end
    M.preloaded=#rows
    if #rows>0 then elite_trace('preloaded elites',#rows) end
end
local POOL_STOCK, CAP_SOURCE = 20, 'wh3pt_elite_stock'
local function pool_units()
    local pool = faction():mercenary_pool()
    assert(pool and not pool:is_null_interface(), '当前势力没有可用的原生招募池')
    return pool:mercenary_pool_units()
end
-- The campaign HUD checks the chieftain alert even with no panel open.
-- The native UI can keep the first pool entry after an append moves the array.
-- Publish numbers only, from the same fresh enumeration used by both writers.
local function publish_chieftain_stock(entries)
    if faction_name ~= 'wh3_dlc25_nur_tamurkhan' then return end
    local keys = STRATEGIC.chieftain_units
    assert(keys and keys[1] and common and common.set_context_value, '酋长库存接口不可用')
    for _, key in ipairs(keys) do
        local count = entries[key] and entries[key].count or 0
        if elite.chief_stock[key] ~= count then
            common.set_context_value('wh3pt_chief_' .. key, count)
            elite.chief_stock[key] = count
        end
    end
end
local function pool_entries()
    local list, result, ready = pool_units(), {}, {}
    for i = 0, list:num_items() - 1 do
        local entry = list:item_at(i)
        local key, count, max = entry:unit_record():key(), entry:unit_count(), entry:current_max_units()
        result[key] = {count=count, max=max, index=i, duplicate=result[key] ~= nil}
        if count == POOL_STOCK and max == POOL_STOCK then ready[key] = true end
    end
    publish_chieftain_stock(result)
    local orig = elite.original_keys
    for key, v in pairs(M.native_ready or {}) do
        if v and not (orig and orig[key]) then ready[key] = true end
    end
    M.native_ready = ready
    return result
end
function elite.check_append(f)
    if faction_name == 'wh3_dlc25_nur_tamurkhan' and not elite.chief_checked then
        -- A conflicting UI mod can shadow the CCO override. Verify the exact
        -- numeric lookup before the first append, never probe the native list.
        local unit = STRATEGIC.chieftain_units[1]
        local value = common.get_context_value('CcoCampaignFaction', f:command_queue_index(),
            'Chieftains.Wh3ptAvailableCount(DatabaseRecordContext("CcoMainUnitRecord", "' .. unit .. '"))')
        assert(type(value) == 'number' and value == elite.chief_stock[unit],
            '酋长库存界面未通过校验，已暂停新增精英空位，请检查界面模组')
        elite.chief_checked = true
        elite_trace('chieftain stock verified', unit, value)
    end
end
local function register_empty(f, key, reason)
    elite.check_append(f)
    elite.attempted[key] = true
    elite_trace(reason, key)
    cm:add_unit_to_faction_mercenary_pool(f, key, 'wh3_main_regiments_of_renown_pool',
        0, 0, 0, 0, '', '', '', false, key)
end
local function set_pool_capacity(key, entry, target)
    if entry.max ~= target then
        local unit = pool_units():item_at(entry.index)
        assert(unit and unit:unit_record():key() == key, '精英库存顺序已变化，请重试')
        local previous = unit:scripted_capacity_bonus_for_source(CAP_SOURCE)
        cm:set_mercenary_pool_unit_scripted_capacity_bonus(unit, previous + target - entry.max, CAP_SOURCE)
    end
end
local function set_pool_stock(f, key, entry, target)
    set_pool_capacity(key, entry, target)
    if target > entry.count then
        cm:add_units_to_faction_mercenary_pool(f:command_queue_index(), key, target - entry.count)
    end
end
local function regiment_owned(def)
    -- Check the original record. WH3 rejects a Movie pack that writes the ownership junction.
    if def.runtime then return true end -- ownership checked at scan and again before writes
    if not common or not common.get_context_value then return false end
    local ok, owned = pcall(common.get_context_value, 'CcoMainUnitRecord', def.id, 'IsOwned')
    if not ok or owned ~= true then return false end
    if def.mod then
        -- A different launcher/profile can omit a pack selected at install.
        -- Only register a mod if both original and private records resolve.
        for _, key in ipairs({def.id, def.native_key}) do
            local found, value = pcall(common.get_context_value, 'CcoMainUnitRecord', key, 'Key')
            if not found or value ~= key then return false end
        end
    end
    return true
end
local function native_wanted(def)
    if not M.native_enabled or not regiment_owned(def) then return false end
    if regiment_belongs_to_faction(def, faction()) then
        return not (M.native_excluded and M.native_excluded[def.id])
    end
    return M.native_selected[def.id] == true
end
-- A manual restart activates only the clicked roster. Keep remembered
-- foreign/mod choices separate until the player turns the master switch on.
-- Stamp picks so a later scan (even after reloading) cannot wake paused IDs.
function elite.remembered(def)
    return cm:get_saved_value(setting(def.runtime and 'mod_ror_stock' or 'native_ror',def.id))==true
end
function elite.active_pick(def)
    return elite.remembered(def) and (not elite.batch
        or cm:get_saved_value(setting('native_ror_pick',def.id))==elite.batch)
end
function elite.save_pick(def,on,remember)
    M.native_selected[def.id]=on
    cm:set_saved_value(setting(def.runtime and 'mod_ror_stock' or 'native_ror',def.id),remember or on)
    if elite.batch then cm:set_saved_value(setting('native_ror_pick',def.id),on and elite.batch or 0) end
end
local function has_unready_wanted()
    if not M.native_enabled then return false end
    local ok, f = pcall(faction)
    if not ok or not f then return false end
    for _, def in ipairs(STRATEGIC.units) do
        if not M.native_ready[def.native_key] and native_wanted(def) then
            return true
        end
    end
    return false
end
local function pending_wanted_info()
    local count, first_name = 0, nil
    for _, def in ipairs(elite.originals) do
        if not M.native_ready[def.native_key] and native_wanted(def) then
            count = count + 1
            if not first_name then first_name = strategic_name(def) end
        end
    end
    return count, first_name
end
local function sync_native_pool()
    elite_trace('sync: read pool', faction_name)
    local f, entries, expected = faction(), pool_entries(), {}
    if elite.registering then
        local def, entry = elite.registering, entries[elite.registering.native_key]
        if native_wanted(def) then
            if not entry then
                elite.checks = elite.checks + 1
                if elite.checks < 5 then return nil end
                elite.registering = nil
                error('游戏未登记' .. strategic_name(def) .. '，请再点一次开启精英招募')
            end
            -- The native registration, capacity update and first stock change
            -- must be consumed on different campaign updates. Keep only the key
            -- between callbacks and re-enumerate the live pool each time.
            set_pool_capacity(def.native_key, entry, POOL_STOCK)
            elite.fresh[def.native_key] = nil
            elite.registering = nil
            return nil
        elseif not entry and elite.checks < 5 then
            elite.checks = elite.checks + 1
            return nil
        end
        if entry then elite.fresh[def.native_key] = true end
        elite.registering = nil
    end
    local fresh_upgraded = false
    for _, def in ipairs(elite.originals) do
        local key = def.native_key
        local entry = entries[key]
        if native_wanted(def) and entry and elite.fresh[key] then
            set_pool_capacity(key, entry, POOL_STOCK)
            elite.fresh[key] = nil
            fresh_upgraded = true
        end
    end
    if fresh_upgraded then return nil end
    for _, def in ipairs(elite.originals) do
        local wanted = native_wanted(def)
        if wanted and not entries[def.native_key] then
            local key = def.native_key
            register_empty(f, key, 'register empty')
            elite.registering, elite.checks = def, 0
            return nil
        end
        if entries[def.native_key] then expected[def.native_key] = wanted and POOL_STOCK or 0 end
    end
    for _, def in ipairs(elite.originals) do
        local key = def.native_key
        local entry = entries[key]
        if entry then
            local count = expected[key]
            if entry.count ~= count or entry.max ~= count then
                elite_trace('sync: pool add', key, count, entry.count)
                set_pool_stock(f, key, entry, count)
                elite_trace('sync: pool add done', key)
            end
        end
    end
    local ok_mod, mod_expected, changed = pcall(extra.runtime.stock, f, entries)
    if ok_mod and changed then return nil end
    if not ok_mod then
        elite_trace('mod stock failed', tostring(mod_expected))
        mod_expected = false
    end
    -- Native per-army RoR limit (including Nagash's 2-slot limit).
    elite_trace('sync: cap bundle', M.native_enabled)
    if M.native_enabled then
        local bundle = cm:create_new_custom_effect_bundle(PREFIX .. 'native_ror')
        if not bundle or bundle:is_null_interface() then error('缺少精英上限效果定义，请更新修改包') end
        if not bundle:add_effect('wh3_main_effect_recruitment_cap_ror_units', 'faction_to_force_own', 9999) then
            error('游戏拒绝精英数量上限效果')
        end
        bundle:set_duration(0)
        cm:apply_custom_effect_bundle_to_faction(bundle, f)
    else
        cm:remove_effect_bundle(PREFIX .. 'native_ror', faction_name)
    end
    elite_trace('sync: done')
    return expected, mod_expected
end
local function verify_native_pool(expected, mod_expected)
    elite_trace('verify: read pool')
    local entries = pool_entries()
    for key, count in pairs(expected) do
        local entry = entries[key]
        if (not entry and count > 0) or (entry and (entry.count ~= count or entry.max ~= count)) then
            error('原生招募池回读不一致，请重新开启精英解锁')
        end
    end
    local bundles, cap_found = faction():effect_bundles(), false
    for i = 0, bundles:num_items() - 1 do
        local bundle = bundles:item_at(i)
        if bundle:key() == PREFIX .. 'native_ror' then
            local effects = bundle:effects()
            for j = 0, effects:num_items() - 1 do
                local e = effects:item_at(j)
                if e:key() == 'wh3_main_effect_recruitment_cap_ror_units'
                    and e:scope() == 'faction_to_force_own' and e:value() >= 9999 then cap_found = true end
            end
        end
    end
    if cap_found ~= M.native_enabled then error('精英军队数量上限效果未生效，请重试') end
    if mod_expected == false then error('Mod 招募池同步失败，请检查精英日志') end
    local notice=extra.runtime.verify(mod_expected, entries, faction())
    elite_trace('verify: done')
    return notice
end
local function native_recruitment_display()
    if type(find_uicomponent) ~= 'function' then return nil end
    return find_uicomponent(core:get_ui_root(), 'main_units_panel', 'recruitment_options', 'mercenary_display')
end
local function arrange_native_cards()
    -- Native recruitment rebuilds its cards when the pool changes. Never retain
    -- UIComponent handles across callbacks: pcall cannot catch stale C++ pointers.
    elite_trace('arrange: find display')
    local display = native_recruitment_display()
    if not display or not display:Visible(true) then
        elite_trace('arrange: display closed')
        return
    end
    -- Collapse only matched pairs in this native list. Keep a marker ON the
    -- original so restoration never depends on a cached C++ UI handle.
    -- Off-screen cards still count: Visible(false) ignores scroll clipping.
    local by_key, budget = {}, 20000
    local known, cards, boxes, named, list_view = {}, {}, {}, {}, nil
    local function cell_key(u)
        if type(u) == 'userdata' and u.Address then
            local ok, addr = pcall(u.Address, u)
            if ok and addr ~= nil then return tostring(addr) end
        end
        return u
    end
    for _, def in ipairs(STRATEGIC.units) do known[def.id] = true; known[def.native_key] = true end
    local function walk(node, depth, entry, cell, in_view)
        if depth > 24 or budget <= 0 or (cell and named[cell_key(cell)]) then return end
        budget = budget - 1
        local id = node:Id()
        if id == 'unit_listview_holder' or id==PREFIX..'dynamic_list' or id==PREFIX..'elite_tabs' then return end
        local card = entry or node
        local key, record = known[id] and id or nil, nil
        if not key and node.GetContextObject then
            local ok, ctx_obj = pcall(node.GetContextObject, node, 'CcoMainUnitRecord')
            if ok and ctx_obj then
                local ok_v, value = pcall(ctx_obj.Call, ctx_obj, 'Key')
                if ok_v and type(value) == 'string' and value ~= '' then
                    record = value
                    if known[value] then key = value end
                end
            end
        end
        if key and not by_key[key] then by_key[key] = card end
        -- Cells of the horizontal list are the cards; one is done once it has a name.
        if cell and (key or record) then
            named[cell_key(cell)] = true
            cards[#cards + 1] = {node = cell, key = key or record}
            return
        end
        if id == 'listview' then
            in_view = true
            list_view = list_view or node
        end
        local row = in_view and id == 'list_box'
        if row then boxes[#boxes + 1] = node end
        for i = 0, node:ChildCount() - 1 do
            local addr = node:Find(i)
            local child = addr and UIComponent(addr) or nil
            if child then
                local next_entry = id == 'list_box' and child or entry
                walk(child, depth + 1, next_entry, row and child or cell, in_view)
            end
        end
    end
    elite_trace('arrange: walk')
    walk(display, 0, nil, nil, false)
    elite_trace('arrange: reveal', #cards, #boxes, 20000 - budget)
    elite_tabs.reveal(cards)
    elite_trace('arrange: duplicates')
    for _, def in ipairs(elite.originals) do
        local unlocked = by_key[def.native_key]
        local original = by_key[def.id]
        if original and original ~= unlocked then
            local address = original:Find(PREFIX .. 'duplicate_hidden')
            local marker = address and UIComponent(address) or nil
            local replace = native_wanted(def) and unlocked and unlocked:Visible(false)
            if replace and original:Visible(false) then
                elite_trace('arrange: hide original', def.id, marker and 'marked' or 'new marker')
                if not marker then
                    marker = UIComponent(original:CreateComponent(PREFIX .. 'duplicate_hidden', 'ui/wh3pt/label'))
                    marker:SetVisible(false)
                end
                marker:SetStateText('hidden')
                original:SetVisible(false)
            elseif not replace and marker and marker:GetStateText() == 'hidden' then
                elite_trace('arrange: show original', def.id)
                original:SetVisible(true)
                marker:SetStateText('')
            end
        end
    end
    elite_trace('arrange: tabs')
    local found = display:Find('mercenary_recruitment_pool_list', false)
    elite_tabs.apply(found and UIComponent(found) or nil, list_view, boxes, cards, M.native_enabled)
    elite_trace('arrange: done')
end
local function recruitment_drawer_open()
    if pre_battle_open() then return true end
    if type(find_uicomponent) ~= 'function' then return false end
    local ok_d, display = pcall(native_recruitment_display)
    if ok_d and display and display:Visible(true) then return true end
    local ok_r, drawer = pcall(find_uicomponent, core:get_ui_root(), 'main_units_panel', 'recruitment_options')
    return ok_r and drawer and drawer:Visible(true)
end
local function next_preseed_index(entries, first)
    for i = first, #elite.originals do
        local def = elite.originals[i]
        if not entries[def.native_key] and not elite.attempted[def.native_key] and regiment_owned(def) then
            return i
        end
    end
end
local schedule_native_preseed
schedule_native_preseed = function(delay)
    if elite.preseeding then return end
    elite.preseeding = true
    player_callback(function()
        elite.preseeding = false
        if elite.pending or elite.waiting or M.native_syncing then
            schedule_native_preseed(0.3)
            return
        end
        if recruitment_drawer_open() then
            schedule_native_preseed(0.5)
            return
        end
        local ok, f, entries = pcall(function() return faction(), pool_entries() end)
        if not ok or not f or not entries then return end
        if elite.registering then
            local prev = elite.registering
            if entries[prev.native_key] then
                elite.fresh[prev.native_key] = true
                elite.registering, elite.checks = nil, 0
            else
                elite.checks = elite.checks + 1
                if elite.checks < 5 then
                    schedule_native_preseed(0.2)
                    return
                end
                elite.registering, elite.checks = nil, 0
            end
        end
        local index = next_preseed_index(entries, elite.next_index)
        if index then
            local def = elite.originals[index]
            local key = def.native_key
            local ok_add, err = pcall(register_empty, f, key, 'preseed empty')
            if not ok_add then
                elite_trace('preseed failed', key, tostring(err))
                if not elite.attempted[key] then
                    message(short_error(err), true)
                    return
                end
            else
                elite.registering, elite.checks = def, 0
            end
            elite.next_index = index + 1
            schedule_native_preseed(0.35)
            return
        end
        elite_trace('preseed: done')
        if views and views.ui.group == '阵营专属' then views.refresh() end
    end, delay or 0.35)
end
local function maybe_start_preseed()
    if elite.preseeding then return end
    local ok, entries = pcall(pool_entries)
    if not ok or not entries then return end
    local first = next_preseed_index(entries, 1)
    if first then
        -- Revalidate the first candidate after any UI pause, then scan forward.
        elite.next_index = first
        schedule_native_preseed(0.2)
    end
end
local function schedule_native_sync(announce, reason)
    elite_trace('schedule', reason or (announce and 'panel' or 'quiet'), elite.pending and 'already pending' or '')
    elite.announce = elite.announce or announce == true
    if announce and has_unready_wanted() then M.native_syncing = true end
    if elite.pending then return end
    elite.pending = true
    local function step()
        elite.pending = false
        local ok = guarded(function()
            local display = native_recruitment_display()
            if recruitment_drawer_open() then
                -- The open native window retains pointers into the mercenary pool.
                -- Even a successful insertion can crash the next native UI frame.
                if display and display:Visible(true) then arrange_native_cards() end
                if elite.announce then
                    if has_unready_wanted() then M.native_syncing = true end
                    if render then render() end
                    message('已记录选择。请关闭游戏的精英招募窗口、招募栏或战前窗口，关闭后自动更新招募池')
                end
                if not elite.waiting then
                    elite.waiting = true
                    elite_trace('sync: waiting for recruitment window to close')
                    local function wait_for_close()
                        if recruitment_drawer_open() then
                            player_callback(wait_for_close, 0.3)
                        else
                            elite.waiting = false
                            schedule_native_sync(false, 'recruitment window closed')
                        end
                    end
                    player_callback(wait_for_close, 0.3)
                end
                return
            end
            local expected, mod_expected = sync_native_pool()
            if not expected then
                M.native_syncing = true
                if elite.announce then
                    local remaining, name = pending_wanted_info()
                    if remaining > 0 then
                        message('正在登记精英招募池（剩余 ' .. remaining .. ' 项：' .. name .. '），完成后再开招募框')
                    else
                        message('正在等待游戏确认招募池变更…')
                    end
                end
                if render then guarded(render) end
                elite.pending = true
                elite_trace('schedule', 'resume registration', '')
                player_callback(step, 0.2)
                return
            end
            local report = elite.announce
            if mod_expected then mod_expected.focus=elite.focus end
            elite.announce,elite.focus = false,nil
            local revision = elite.revision
            player_callback(function()
                if revision ~= elite.revision then
                    elite_trace('verify: superseded')
                    return
                end
                local verified = guarded(function()
                    local notice=verify_native_pool(expected, mod_expected)
                    M.native_syncing = false
                    arrange_native_cards()
                    if report then message(notice or (M.native_enabled and '精英招募池已更新，可打开游戏的精英招募窗口' or '精英解锁已关闭，已招募部队保留')) end
                end)
                if not verified then M.native_syncing = false end
                elite_trace('render')
                if render then guarded(render) end
                elite_trace('render: done')
                maybe_start_preseed()
            end, 0.1)
        end)
        if not ok then
            M.native_syncing = false
            elite.announce, elite.focus = false, nil
            if render then guarded(render) end
        end
    end
    player_callback(step, 0.1)
end
set_native_recruitment = function(enabled, quiet)
    faction()
    elite.revision = elite.revision + 1
    elite.focus=nil
    M.native_enabled = enabled == true
    if M.native_enabled and M.native_excluded then
        if elite.batch then
            elite.batch=nil
            cm:clear_saved_value(setting('native_ror','batch'))
            for _,def in ipairs(STRATEGIC.units) do M.native_selected[def.id]=elite.remembered(def) end
        end
        for id, excl in pairs(M.native_excluded) do
            if excl then
                M.native_excluded[id] = false
                cm:set_saved_value(setting('native_ror_excl', id), false)
            end
        end
    end
    cm:set_saved_value(setting('native_ror', 'enabled'), M.native_enabled)
    schedule_native_sync(not quiet)
end
local function select_native_regiment(index)
    local f = faction()
    local def = assert(STRATEGIC.units[index], '未知精英兵种')
    if def.runtime and not (M.native_enabled and M.native_selected[def.id]) then
        assert(extra.runtime.valid(def.id), '该 Mod 兵种当前不可用')
    end
    assert(regiment_owned(def), '游戏未确认拥有此精英兵种')
    elite.focus=def.runtime and def.id or nil
    elite.revision = elite.revision + 1
    if not M.native_enabled then
        local serial=setting('native_ror','serial')
        elite.batch=(tonumber(cm:get_saved_value(serial)) or 0)+1
        cm:set_saved_value(serial,elite.batch)
        cm:set_saved_value(setting('native_ror','batch'),elite.batch)
        M.native_selected={}
        for _,u in ipairs(elite.originals) do
            if regiment_belongs_to_faction(u,f) then
                M.native_excluded[u.id]=true
                cm:set_saved_value(setting('native_ror_excl',u.id),true)
            end
        end
        M.native_enabled=true
        cm:set_saved_value(setting('native_ror','enabled'),true)
    end
    local add
    if regiment_belongs_to_faction(def,f) then
        add=M.native_excluded[def.id]==true
        M.native_excluded[def.id]=not add
        cm:set_saved_value(setting('native_ror_excl',def.id),not add)
    else
        add=not M.native_selected[def.id]
        elite.save_pick(def,add)
    end
    elite_trace('click',def.id,add and 'add' or 'remove')
    schedule_native_sync(true)
end

local function run_command_action(id, raw)
    if M.busy then error('请等待上一次操作回读完成') end
    local f = faction()
    if id == 'auto_upgrade_reserve' then
        local def_up = assert(command_defs.auto_upgrade, '未知指令：auto_upgrade')
        local res = validate(def_up, raw or cmd_draft.auto_upgrade)
        auto_upgrade.set_reserve(res)
        cmd_draft.auto_upgrade = tostring(res)
        if render then guarded(render) end
        return
    end
    local def = assert(command_defs[id], '未知指令：' .. tostring(id))
    if id == 'preset_campaign' then
        apply_preset(CAMPAIGN_PRESET, '战役发育预设')
        return
    elseif id == 'preset_battle' then
        apply_preset(BATTLE_PRESET, '精锐战斗预设')
        return
    elseif id == 'full_map' then
        local desired = not M.full_map
        if M.full_map_pending then desired = M.full_map end
        set_full_map(raw ~= false and desired)
        message(M.full_map and '地图全开已开启' or '已恢复正常战争迷雾')
    elseif id == 'mortarchs' then
        mortarch_actions.toggle()
    elseif id == 'mortarch_buildings' then
        mortarch_actions.unlock_buildings()
        extra.towns.refresh_rituals()
    elseif id == 'auto_upgrade' then
        if not auto_upgrade.enabled() and raw ~= nil then
            local res = validate(def, raw)
            auto_upgrade.set_reserve(res, true)
            cmd_draft.auto_upgrade = tostring(res)
            auto_upgrade.toggle()
        else
            auto_upgrade.toggle()
        end
    elseif id == 'auto_skills' then
        auto_skills.toggle()
    elseif id == 'teleport' then
        extra.teleport.toggle()
    elseif id == 'teleport_camera' then
        extra.teleport.to_camera()
    elseif id == 'points_per_rank' then
        local n = validate(def, raw or cmd_draft[id])
        auto_skills.set_per_rank(n)
        cmd_draft[id] = tostring(n)
        views.sync_cmd_input(id)
        if n > 1 and not auto_skills.available() then
            message('已保存每级点数，技能互斥表缺失，补点已暂停', true)
        else
            message('我方领主和英雄今后每升一级共获 ' .. n .. ' 点技能点')
        end
    elseif id == 'skill_points' then
        local pts = validate(def, raw or cmd_draft[id])
        target_actions.skill_points(pts)
        cmd_draft[id] = tostring(pts)
    elseif id == 'unit_rank' then
        local rank = validate(def, raw or cmd_draft[id])
        target_actions.rank(rank)
        cmd_draft[id] = tostring(rank)
    elseif id == 'treasury' then
        local amount = validate(def, raw or cmd_draft[id])
        if amount <= 0 then error('注入资金必须大于 0') end
        if not cm.treasury_mod then error('当前战役环境不支持国库修改接口') end
        cm:treasury_mod(faction_name, amount)
        cmd_draft[id] = tostring(amount)
        local now = f.treasury and f:treasury() or nil
        message('已注入 +' .. tostring(amount) .. ' 金' .. (now and ('（国库 ' .. tostring(now) .. '）') or ''))
    elseif id == 'move_all' or id == 'move_selected' then
        if not cm.replenish_action_points then error('当前战役环境不支持行动力恢复接口') end
        local cqis, used_sel = collect_characters(f, id == 'move_selected')
        if #cqis == 0 then
            error(id == 'move_selected' and '请先选中我方在役领主或英雄，再恢复行动力' or '当前势力没有可恢复行动力的在役角色')
        end
        for _, cqi in ipairs(cqis) do
            cm:replenish_action_points(lookup_str(cqi))
        end
        message(used_sel and '已补满选中角色移动力' or ('已补满 ' .. tostring(#cqis) .. ' 名在役角色移动力'))
    elseif id == 'xp_selected' or id == 'xp_all' then
        local amount = validate(def, raw or cmd_draft[id])
        if amount <= 0 then error('注入经验必须大于 0') end
        if not cm.add_agent_experience then error('当前战役环境不支持经验注入接口') end
        local cqis, used_sel = collect_characters(f, id == 'xp_selected')
        if #cqis == 0 then
            error(id == 'xp_selected' and '请先选中我方在役领主或英雄，再注入经验' or '当前势力没有可注入经验的在役角色')
        end
        for _, cqi in ipairs(cqis) do
            cm:add_agent_experience(lookup_str(cqi), amount)
        end
        cmd_draft[id] = tostring(amount)
        message(used_sel and ('已为选中角色 +' .. tostring(amount) .. ' 经验') or ('已为 ' .. tostring(#cqis) .. ' 名角色 +' .. tostring(amount) .. ' 经验'))
    elseif id == 'settlement_level' then
        local lv = validate(def, raw or cmd_draft[id])
        extra.ops.settlement_level(lv)
        cmd_draft[id] = tostring(lv)
    elseif id == 'province_growth_add' then
        local pts = validate(def, raw or cmd_draft[id])
        extra.ops.province_growth_add(pts)
        cmd_draft[id] = tostring(pts)
    elseif id == 'province_purify' then
        extra.ops.province_purify()
    elseif id == 'region_transfer' then
        extra.ops.region_transfer()
    elseif id == 'heal_army' then
        extra.ops.heal_army()
    elseif id == 'revive_wounded' then
        extra.ops.revive_wounded()
    elseif id == 'respec_skills' then
        assert(not auto_skills.busy(M.selected_cqi), '该角色技能点仍在核对，请稍后重试')
        extra.ops.respec_skills()
    elseif id == 'clean_traits' then
        extra.ops.clean_traits()
    elseif id == 'diplo_peace' then
        extra.ops.diplo_peace()
    elseif id == 'diplo_trade' then
        extra.ops.diplo_trade()
    elseif id == 'diplo_vassal' then
        extra.ops.diplo_vassal()
    elseif id == 'diplo_confed' then
        extra.ops.diplo_confed()
    end
    if render then guarded(render) end
end

-- ===========================================================================
-- Full snapshots for clear and profile loading. Presets own only their changed fields.
-- ===========================================================================
local function snapshot(with_inputs)
    if with_inputs then
        if M.busy or income_actions.pending() then error('请等待上一次操作回读完成') end
        faction()
        views.capture()
    end
    local sel_copy, excl_copy = {}, {}
    for k, v in pairs(M.native_selected or {}) do if v then sel_copy[k] = true end end
    for k, v in pairs(M.native_excluded or {}) do if v then excl_copy[k] = true end end
    local snap = {features = {}, buffs = extra.buffs.snapshot(), native = M.native_enabled,
        full_map = M.full_map,
        native_selected = sel_copy, native_excluded = excl_copy,
        mortarchs = mortarch_actions and mortarch_actions.enabled() or false,
        town_tiers = extra.towns and extra.towns.enabled() or false,
        auto_upgrade = auto_upgrade and auto_upgrade.enabled() or false,
        auto_upgrade_reserve = auto_upgrade and auto_upgrade.reserve() or 0,
        points_per_rank = auto_skills.per_rank(),
        auto_skills = auto_skills and auto_skills.enabled() or false}
    if elite.batch then
        snap.native_batch,snap.remembered=elite.batch,{}
        for _,def in ipairs(STRATEGIC.units) do
            if elite.remembered(def) then snap.remembered[def.id]=true end
        end
    end
    if with_inputs then snap.inputs = {auto_upgrade = cmd_draft.auto_upgrade}
    else snap.faction_special = extra.faction.snapshot() end
    for _, def in ipairs(CATALOG) do
        local ok, active, actual = pcall(read, def)
        if with_inputs then
            if not ok then error(def.label .. '：无法读取当前开关') end
            if not def.toggle then snap.inputs[def.id] = draft[def.id] end
        end
        if ok and active then snap.features[def.id] = actual end
    end
    return snap
end

-- Income applies through its own deferred read-back; wait for it before judging.
local function when_settled(fn)
    if pre_battle_open() then fn(); return end
    local function poll()
        if income_actions.pending() then player_callback(poll, 0.2); return end
        fn()
    end
    player_callback(poll, 0.1)
end

local function restore_switches(snap, loading)
    local switch_changed = 0
    local native_dirty = snap.native ~= M.native_enabled
    if snap.native_selected or snap.native_excluded then
        extra.runtime.profile(snap.mod_choices)
        if elite.batch~=snap.native_batch then
            elite.batch=snap.native_batch
            if elite.batch then cm:set_saved_value(setting('native_ror','batch'),elite.batch)
            else cm:clear_saved_value(setting('native_ror','batch')) end
            native_dirty=true
        end
        for _, def in ipairs(STRATEGIC.units) do
            if snap.native_selected then
                local ws = snap.native_selected[def.id] == true
                local remember = ws or (snap.remembered and snap.remembered[def.id]==true) or false
                if (M.native_selected[def.id] == true) ~= ws or elite.remembered(def)~=remember
                    or elite.active_pick(def)~=ws then
                    elite.save_pick(def,ws,remember)
                    native_dirty = true
                end
            end
            if snap.native_excluded then
                local we = snap.native_excluded[def.id] == true
                if (M.native_excluded[def.id] == true) ~= we then
                    M.native_excluded[def.id] = we
                    cm:set_saved_value(setting('native_ror_excl', def.id), we)
                    native_dirty = true
                end
            end
        end
    end
    if native_dirty then
        elite.revision = elite.revision + 1
        M.native_enabled = snap.native == true
        cm:set_saved_value(setting('native_ror', 'enabled'), M.native_enabled)
        schedule_native_sync(false)
        switch_changed = switch_changed + 1
    end
    if mortarch_actions and mortarch_actions.supported() and snap.mortarchs ~= mortarch_actions.enabled() then
        mortarch_actions.toggle(snap.mortarchs)
        switch_changed = switch_changed + 1
    end
    if snap.buffs and extra.buffs.apply(snap.buffs, loading) then switch_changed = switch_changed + 1 end
    if snap.faction_special and extra.faction.apply(snap.faction_special) then switch_changed = switch_changed + 1 end
    if extra.towns then extra.towns.ensure() end
    if extra.slots then extra.slots.ensure() end
    if auto_upgrade then
        local want_res = snap.auto_upgrade_reserve or 0
        local changed_reserve = want_res ~= auto_upgrade.reserve()
        if changed_reserve then
            auto_upgrade.set_reserve(want_res, true)
            cmd_draft.auto_upgrade = tostring(want_res)
            if views and views.sync_cmd_input then views.sync_cmd_input('auto_upgrade') end
        end
        if snap.auto_upgrade ~= auto_upgrade.enabled() then
            auto_upgrade.toggle(snap.auto_upgrade)
            switch_changed = switch_changed + 1
        elseif changed_reserve then
            switch_changed = switch_changed + 1
        end
    end
    if snap.points_per_rank then
        if snap.points_per_rank ~= auto_skills.per_rank() then
            auto_skills.set_per_rank(snap.points_per_rank)
            switch_changed = switch_changed + 1
        end
        cmd_draft.points_per_rank = tostring(snap.points_per_rank)
        views.sync_cmd_input('points_per_rank')
    end
    if auto_skills and snap.auto_skills ~= auto_skills.enabled() then
        auto_skills.toggle(snap.auto_skills)
        switch_changed = switch_changed + 1
    end
    if not snap.inputs and extra.teleport and extra.teleport.enabled() then
        extra.teleport.toggle(false)
        switch_changed = switch_changed + 1
    end
    return switch_changed, native_dirty
end

local function restore(snap, title, loading, on_ready)
    if M.busy then error('请等待上一次操作回读完成') end
    local f, changed, switch_changed, native_dirty = faction(), {}, 0, false
    local action = loading and '加载配置' or ('撤销' .. title)
    local skipped = {}
    if loading and snap.mortarchs and not mortarch_actions.supported() then
        skipped[#skipped + 1] = '死亡统帅'
    end
    if loading and snap.auto_skills and not auto_skills.available() then
        skipped[#skipped + 1] = '自动加点'
        snap.auto_skills = false
    end
    for _, def in ipairs(CATALOG) do
        local applied = snap.preset and snap.preset[def.id]
        if not snap.preset or applied ~= nil then
            local want = snap.features[def.id]
            local ok, active, actual = pcall(read, def)
            if not ok and (snap.inputs or snap.preset) then error(def.label .. '：无法读取当前开关') end
            -- Leave later manual edits (including turning a preset item off) alone.
            if ok and (not snap.preset or (active and math.abs(actual - applied) <= 0.001)) then
                local retry = def.income and income_actions.failure()
                if want ~= nil and (retry or not active or math.abs((actual or 0) - want) > 0.001) then
                    changed[#changed + 1] = {def = def, val = want}
                elseif want == nil and (active or retry) then
                    changed[#changed + 1] = {def = def}
                end
            end
        end
    end
    -- Try the shroud before writing any other settings or replacing the undo token.
    if snap.full_map ~= nil and set_full_map(snap.full_map) then
        switch_changed = switch_changed + 1
    end
    -- Disable before enabling so mutually exclusive bundles (e.g. healing/revive) never collide.
    for _, c in ipairs(changed) do
        if c.val == nil then disable_feature(c.def) end
    end
    for _, c in ipairs(changed) do
        if c.val ~= nil then apply_single_bundle(f, c.def, c.val) end
    end
    if not snap.preset then
        local count
        count, native_dirty = restore_switches(snap, loading)
        switch_changed = switch_changed + count
    end
    if on_ready then on_ready() end
    M.busy = true
    note_wait('正在' .. action .. '……')
    when_settled(function()
        M.busy = false
        guarded(function()
            for _, c in ipairs(changed) do
                if c.def.income and income_actions.failure() then error(income_actions.failure()) end
                local active, actual = read(c.def)
                if c.val then
                    if not active or math.abs(actual - c.val) > 0.001 then error(c.def.label .. '：' .. action .. '回读不一致') end
                    set_draft(c.def.id, c.val)
                    cm:set_saved_value(setting(c.def.id, 'value'), c.val)
                elseif active then
                    error(c.def.label .. '：' .. action .. '后仍在生效')
                end
            end
            -- Never write an unapplied draft into the active manual battle
            -- setting. Keep the two values separate across campaign reloads.
            if snap.inputs then
                for id, value in pairs(snap.inputs) do
                    if id == 'auto_upgrade' then
                        cmd_draft.auto_upgrade = tostring(value)
                        views.sync_cmd_input(id)
                    else
                        draft[id] = tostring(value)
                        views.sync_input(id)
                    end
                    cm:set_saved_value(setting(id, 'profile_input'), tostring(value))
                end
            end
            if #skipped > 0 then
                message('已加载配置，跳过不支持的' .. table.concat(skipped, '、'))
            elseif loading then
                message(native_dirty and '已加载配置，精英招募池将在窗口关闭后同步' or '已加载配置，可在下方撤销')
            else
                message('已' .. action .. '，恢复 ' .. tostring(#changed + switch_changed) .. ' 项')
            end
        end)
        if render then guarded(render) end
    end)
end

local function profile_action(save, offer_undo)
    local before = snapshot(true)
    local f = faction()
    if save then
        extra.profile.save(before, f)
        message('已保存配置，新战役可在总览一键加载')
        return
    end
    local snap = extra.profile.load(f)
    restore(snap, '加载配置', true, function() offer_undo('加载配置', before) end)
end

-- ===========================================================================
-- UI wiring: the kit draws, the views decide what to draw, this file acts.
-- ===========================================================================
local K = create_kit({prefix = PREFIX, fonts = UI_FONTS, controls = controls, pages = #PAGES})
elite_tabs = create_elite_tabs({units = STRATEGIC.units, prefix = PREFIX, px = K.px, make = K.make, chars=K.utf8_chars, model=M,
    dynamic=function() return extra.runtime.dynamic_list() end})
views = create_views({
    spawn = function() return extra.spawn end,
    buffs = function() return extra.buffs end, faction_actions = function() return extra.faction end,
    prefix = PREFIX, kit = K, model = M, pages = PAGES, commands = COMMANDS, strategic = STRATEGIC,
    presets = {campaign = CAMPAIGN_PRESET, battle = BATTLE_PRESET},
    definitions = definitions, command_defs = command_defs, draft = draft, cmd_draft = cmd_draft,
    favourites = favourites, controls = controls,
    faction = faction, faction_name = function() return faction_name end, read = read, active_items = active_items,
    apply = apply, apply_preset = apply_preset, clear_all = clear_all, command = run_command_action,
    set_resource = set_resource, native_toggle = function(enabled) set_native_recruitment(enabled) end,
    mod_buy = function(id)
        if not guarded(function() extra.runtime.purchase(id) end) then M.dynamic_message=M.status end
        arrange_native_cards()
    end,
    mod_stock = function(id) select_native_regiment(extra.runtime.index(id)) end,
    mod_rescan = function() extra.runtime.request(true) end,
    gear_rescan = function() extra.gear_scan.request(true) end,
    native_select = select_native_regiment, elite_tabs = function() return elite_tabs end,
    arrange_native_cards = arrange_native_cards, targets = function() return target_actions end,
    mortarchs = function() return mortarch_actions end, auto_upgrade = function() return auto_upgrade end,
    auto_skills = function() return auto_skills end, teleport = function() return extra.teleport end,
    ancillaries = function() return extra.ancillaries end, ops = function() return extra.ops end, income = income_actions,
    resource_interface = function(def) return resource_interface(def) end,
    regiment_belongs = regiment_belongs_to_faction, regiment_owned = regiment_owned, strategic_name = strategic_name,
    collect_characters = collect_characters, setting = setting, validate = validate,
    message = message, guarded = guarded, snapshot = snapshot, restore = restore, profile = profile_action,
})
render, create_ui = views.render, views.create_ui

local function is_toggle_shortcut(s)
    return type(s) == 'string' and (
        s == 'camera_bookmark_view0' or s == 'toggle_stream_pause'
        or s == 'script_F8' or s == 'F8' or s == 'F9'
    )
end

reset_player_context = function(starting)
    player_epoch = player_epoch + 1
    M.status, M.status_error = '已匹配当前玩家阵营', false
    if extra.buffs then guarded(extra.buffs.reset) end
    if extra.faction then guarded(extra.faction.reset) end
    if extra.towns then guarded(extra.towns.reset) end
    if extra.slots then guarded(extra.slots.reset) end
    manual_battle.migrate()
    if income_actions.reset then income_actions.reset() end
    income_actions.migrate()
    if target_actions then target_actions.reset() end
    if mortarch_actions and mortarch_actions.reset then mortarch_actions.reset() end
    if auto_upgrade then auto_upgrade.reset() end
    -- start() constructs a fresh worker. Only resume a saved adjustment once.
    if auto_skills and not starting then auto_skills.reset() end
    if extra.teleport then extra.teleport.reset() end
    if extra.spawn then extra.spawn.reset() end
    if extra.ancillaries then extra.ancillaries.reset() end
    if extra.ops then extra.ops.reset() end
    M.selected_cqi, M.busy, M.native_syncing, M.native_ready = nil, false, false, {}
    elite.pending, elite.waiting, elite.announce = false, false, false
    elite.focus,M.dynamic_message=nil,nil
    elite_tabs.select('all')
    elite.registering, elite.checks = nil, 0
    elite.preseeding, elite.next_index, elite.attempted, elite.fresh = false, 1, {}, {}
    elite.chief_stock, elite.chief_checked, elite.chief_pending = {}, false, false
    elite.revision = elite.revision + 1
    for _, def in ipairs(CATALOG) do
        definitions[def.id] = def
        local saved = cm:get_saved_value(setting(def.id, 'profile_input')) or cm:get_saved_value(setting(def.id, 'value'))
        local ok, value = pcall(validate, def, saved)
        draft[def.id] = tostring(ok and value or def.default)
        favourites[def.id] = cm:get_saved_value(setting(def.id, 'favourite')) == true
    end
    for _, cmd in ipairs(COMMANDS) do
        command_defs[cmd.id] = cmd
        if cmd.id == 'points_per_rank' then
            cmd_draft[cmd.id] = tostring(auto_skills and auto_skills.per_rank() or 1)
        elseif cmd.id == 'auto_upgrade' then
            local saved_res = cm:get_saved_value(setting('auto_upgrade', 'profile_input')) or cm:get_saved_value(setting('auto_upgrade', 'reserve'))
            local ok_r, res_val = pcall(validate, cmd, saved_res)
            cmd_draft[cmd.id] = tostring(ok_r and res_val or cmd.default)
        else
            cmd_draft[cmd.id] = tostring(cmd.default)
        end
        favourites[cmd.id] = cm:get_saved_value(setting(cmd.id, 'favourite')) == true
    end
    M.native_enabled = cm:get_saved_value(setting('native_ror', 'enabled')) == true
    local was_open = M.full_map or M.full_map_pending
    M.full_map = cm:get_saved_value(setting('full_map', 'enabled')) == true
    if M.full_map or was_open then guarded(reapply_full_map) end
    M.native_selected = {}
    M.native_excluded = {}
    elite.batch=tonumber(cm:get_saved_value(setting('native_ror','batch')))
    extra.runtime.reset()
    M.gear_scanning, M.gear_scan_status = false, nil
    if extra.gear_scan and not starting then extra.gear_scan.request() end
    for _, def in ipairs(STRATEGIC.units) do
        M.native_selected[def.id] = elite.active_pick(def)
        M.native_excluded[def.id] = cm:get_saved_value(setting('native_ror_excl', def.id)) == true
    end
    views.reset()
    if cm:get_saved_value(setting('native_ror', 'enabled')) ~= nil then schedule_native_sync(false) end
    maybe_start_preseed()
    extra.runtime.request()
end

local F = {
    spawn=create_character_spawn,
    buffs=create_buffs, faction=create_faction_actions, towns=create_town_tiers, gear_scan=create_gear_scan,
    profile=create_profile, auto_skills=create_auto_skills, target_actions=create_target_actions,
    mortarchs=create_mortarch_actions, auto_upgrade=create_auto_upgrade, teleport=create_teleport,
    ancillaries=create_ancillaries, ops=create_campaign_ops, skills=SKILL_DATA, traits=TRAIT_DATA,
}

local function start()
    if cm:is_multiplayer() then out('[WH3PT] Disabled in multiplayer'); return end
    faction_name = cm:get_local_faction_name(true)
    faction()
    elite.load_catalog()
    M.gear_count = load_mod_catalog('gear',STRATEGIC.ancillaries)
    load_mod_catalog('buff',STRATEGIC.buffs)
    M.gear_missing_reason = nil
    if M.gear_count == nil then
        local function has_manifest(key)
            for _, host in ipairs({common or false, effect or false}) do
                if host and host.get_localised_string then
                    local ok, s = pcall(host.get_localised_string, key)
                    if ok and type(s) == 'string' and s ~= '' and s ~= key then return true end
                end
            end
            return false
        end
        if has_manifest('wh3pt_mod_elites_manifest') or has_manifest('wh3pt_mod_buff_manifest') then
            M.gear_missing_reason = 'no_gear_option'
        elseif io and io.open then
            local ok_f, f = pcall(io.open, 'data/wh3pt_mod_elites.pack', 'rb')
            if ok_f and f then
                local ok_r, head = pcall(function() return f:read(4) end)
                pcall(function() f:close() end)
                if ok_r and head == 'PFH5' then
                    M.gear_missing_reason = 'pack_not_enabled'
                else
                    M.gear_missing_reason = 'no_pack'
                end
            else
                M.gear_missing_reason = 'no_pack'
            end
        else
            M.gear_missing_reason = 'no_pack'
        end
    end
    extra.buffs = F.buffs({catalog=STRATEGIC.buffs, faction=faction, setting=setting, message=message})
    extra.faction = F.faction({data=STRATEGIC, model=M, faction=faction, setting=setting,
        resource=resource_interface, entries=pool_entries, owned=regiment_owned, paused=pre_battle_open,
        region=function() return extra.ops and extra.ops.selected_region() end,
        syncing=function() return M.native_syncing or elite.preseeding or elite.registering ~= nil end,
        callback=player_callback, guard=guarded, message=message, render=function() views.refresh() end})
    extra.towns = F.towns({data=STRATEGIC.town_tiers, faction=faction, setting=setting,
        callback=player_callback, message=message, guard=guarded})
    if STRATEGIC.slot_locks then
        extra.slots = F.towns({data={installed=true, locks=STRATEGIC.slot_locks},
            expansion=true, faction=faction, callback=player_callback, guard=guarded})
    end
    extra.runtime = create_runtime_elites({
        model=M, units=STRATEGIC.units, static_count=#elite.originals, base_ids=STRATEGIC.base_unit_ids, stock=POOL_STOCK,
        categories=STRATEGIC.elite_categories, pools=STRATEGIC.elite_pools, active_pick=elite.active_pick,
        faction=faction, callback=player_callback, setting=setting, trace=elite_trace,
        guard=guarded, message=message, check_append=elite.check_append,
        prebattle=pre_battle_open, redraw=arrange_native_cards,
        update_tabs=elite_tabs.update,
        refresh=function() if views.ui.group == '精英' then views.refresh() end end,
        sync=function(report) schedule_native_sync(report==true, 'live mod stock') end,
    })
    reset_player_context(true)
    -- Both the end-turn sequence and campaign cutscenes can restore the shroud.
    local function refresh_full_map()
        if cm:is_multiplayer() then return end
        local pending = M.full_map_pending
        local ok = guarded(function()
            local previous = faction_name
            faction()
            if previous == faction_name and (M.full_map or pending) then reapply_full_map() end
        end)
        if pending ~= M.full_map_pending then
            if ok and not M.full_map_pending then message('已重新应用地图设置') end
            if render then guarded(render) end
        end
    end
    core:remove_listener('wh3pt_faction_turn')
    core:add_listener('wh3pt_faction_turn', 'FactionTurnStart', function(c)
        return not cm:is_multiplayer() and c:faction():name() == cm:get_local_faction_name(true)
    end, function() guarded(extra.faction.turn) end, true)
    core:remove_listener('wh3pt_map_turn')
    core:add_listener('wh3pt_map_turn', 'FactionTurnStart', function(c)
        return c:faction():name() == cm:get_local_faction_name(true)
    end, refresh_full_map, true)
    core:remove_listener('wh3pt_map_cutscene')
    core:add_listener('wh3pt_map_cutscene', 'ScriptEventCampaignCutsceneCompleted', true, refresh_full_map, true)
    extra.profile = F.profile(CATALOG, STRATEGIC.units, command_defs.auto_upgrade, validate, regiment_belongs_to_faction, command_defs.points_per_rank)
    manual_battle.start()
    income_actions.start()
    local function current_char() return M.selected_cqi and cm:get_character_by_cqi(M.selected_cqi) or nil end
    extra.spawn=F.spawn({data=STRATEGIC.characters,character=current_char,faction=faction,
        callback=player_callback,guard=guarded,message=message,prebattle=pre_battle_open,
        busy=function() return M.busy end,trace=file_journal('wh3pt_characters.log',512*1024),
        refresh=function() if views.ui.spawn and views.ui.visible then views.refresh() end end})
    -- Register selection tracking BEFORE create_teleport so in registration-ordered
    -- event dispatch, teleport's reselect(mover:cqi()) runs after clear_selection.
    local function char_view_open()
        local vui = views and views.ui
        return vui and vui.visible and (vui.group == '军队' or vui.group == '神器'
            or vui.group == '阵营专属' or vui.overlay == 'skill_template')
    end
    core:remove_listener('wh3pt_char_select')
    core:add_listener('wh3pt_char_select', 'CharacterSelected', function(c)
        return c and c.character ~= nil
    end, function(c)
        guarded(function()
            faction()
            local prev = M.selected_cqi
            local ch = c:character()
            if ch and not ch:is_null_interface() and ch.faction and not ch:faction():is_null_interface()
                and ch:faction():name() == faction_name then
                M.selected_cqi = ch:cqi()
            else
                M.selected_cqi = nil
            end
            if M.selected_cqi ~= prev and char_view_open() then views.refresh() end
        end)
    end, true)
    -- lib_campaign_ui clears its selection on the same two events. CharacterDeselected
    -- fires only when no other character takes over, so a switch keeps the new one.
    for _, event in ipairs({'CharacterDeselected', 'SettlementSelected'}) do
        local name = PREFIX .. 'clear_selection_' .. event
        core:remove_listener(name)
        core:add_listener(name, event, true, function()
            guarded(function()
                local prev = M.selected_cqi
                M.selected_cqi = nil
                if prev ~= nil and char_view_open() and (event ~= 'SettlementSelected' or views.ui.group ~= '阵营专属') then
                    views.refresh()
                end
            end)
        end, true)
    end
    auto_skills = F.auto_skills({faction=faction, setting=setting, message=message, data=F.skills,
        respeccing=function(cqi) return extra.ops and extra.ops.respeccing(cqi) end,
        journal=file_journal, callback=player_callback, guard=guarded, render=function() views.refresh() end})
    target_actions = F.target_actions({faction=faction, message=message, adjust_points=auto_skills.adjust_points,
        character=current_char,
        callback=player_callback, guard=guarded, render=function() views.refresh() end})
    mortarch_actions = F.mortarchs({faction=faction, message=message, callback=player_callback, guard=guarded})
    auto_upgrade = F.auto_upgrade({faction=faction, setting=setting, message=message, journal=file_journal,
        permits=function(key) return extra.towns.permits(key) and (not extra.slots or extra.slots.permits(key)) end,
        callback=player_callback, guard=guarded, render=function() views.refresh() end})
    cmd_draft.points_per_rank = tostring(auto_skills.per_rank())
    extra.teleport = F.teleport({faction=faction, message=message, journal=file_journal, character=current_char,
        reselect=function(cqi) M.selected_cqi = cqi end,
        callback=player_callback, guard=guarded, render=function() views.refresh() end})
    extra.ancillaries = F.ancillaries({items=STRATEGIC.ancillaries or {}, faction=faction, message=message,
        journal=file_journal, character=current_char, set_busy=function(flag) M.busy = flag end,
        callback=player_callback, guard=guarded, render=function() views.refresh() end})
    extra.ops = F.ops({traits=F.traits, town_tiers=STRATEGIC.town_tiers.routes,
        town_tiers_enabled=function() return extra.towns and extra.towns.enabled() end,
        skipped_towns=STRATEGIC.town_tiers.skipped,
        permits=extra.towns.permits, faction=faction, message=message,
        journal=file_journal, character=current_char, set_busy=function(flag) M.busy = flag end,
        callback=player_callback, guard=guarded, render=function() views.refresh() end,
        selection_render=function()
            local vui = views and views.ui
            if vui and vui.visible and (vui.group == '内政' or vui.group == '阵营专属') then views.refresh() end
        end})
    core:remove_listener('wh3pt_unit_card_select')
    local saved_scale = cm:get_saved_value(PREFIX .. 'ui_scale')
    K.pref = 0
    for _, v in ipairs(K.UI_SCALE_STEPS) do
        if type(saved_scale) == 'number' and math.abs(saved_scale - v) < 0.001 then K.pref = v end
    end
    local function event_owner(c)
        if c.faction then
            local f = c:faction()
            if f and not f:is_null_interface() then return f:name() end
        end
        if c.performing_faction then
            local f = c:performing_faction()
            if f and not f:is_null_interface() then return f:name() end
        end
        if c.unit then
            local u = c:unit()
            if u and not u:is_null_interface() and u.faction then
                local f = u:faction()
                if f and not f:is_null_interface() then return f:name() end
            end
        end
        if c.character then
            local ch = c:character()
            if ch and not ch:is_null_interface() and ch.faction then
                local f = ch:faction()
                if f and not f:is_null_interface() then return f:name() end
            end
        end
        return nil
    end
    local function context_belongs_to_player(c)
        if type(c) ~= 'table' and type(c) ~= 'userdata' then return true end
        local ok, owner = pcall(event_owner, c)
        return not ok or owner == nil or owner == faction_name
    end
    for _, event in ipairs({'FactionTurnStart','MissionSucceeded'}) do
        local name = PREFIX .. 'discover_elites_' .. event
        core:remove_listener(name)
        core:add_listener(name, event, context_belongs_to_player, function()
            guarded(function() faction(); extra.runtime.request() end)
        end, true)
    end
    -- Purchases and recruitment also change vanilla stock with elite mode off.
    -- Read at the event and once after the campaign has consumed queued changes.
    for _, event in ipairs({'RitualCompletedEvent', 'UnitTrained', 'RecruitmentItemIssuedByPlayer',
                            'FactionTurnStart', 'PanelOpenedCampaign', 'PanelClosedCampaign'}) do
        local name = PREFIX .. 'chief_' .. event
        core:remove_listener(name)
        core:add_listener(name, event, function(c)
            return faction_name == 'wh3_dlc25_nur_tamurkhan' and context_belongs_to_player(c)
        end, function()
            guarded(pool_entries)
            if elite.chief_pending then return end
            elite.chief_pending = true
            player_callback(function()
                elite.chief_pending = false
                guarded(pool_entries)
                if not elite.chief_checked then maybe_start_preseed() end
            end, 0.1)
        end, true)
    end
    for _, event in ipairs({'UnitTrained', 'UnitCreated', 'RecruitmentItemIssuedByPlayer', 'FactionTurnStart', 'PanelOpenedCampaign'}) do
        local name = PREFIX .. 'native_' .. event
        core:remove_listener(name)
        core:add_listener(name, event, true, function(c)
            if not M.native_enabled and event ~= 'FactionTurnStart' then return end
            if not context_belongs_to_player(c) then return end
            if event == 'FactionTurnStart' then guarded(extra.buffs.ensure) end
            if not M.native_enabled then return end
            if event == 'PanelOpenedCampaign' then
                local panel_name = (type(c) == 'table' or type(c) == 'userdata') and c.string
                if panel_name ~= 'units_recruitment' and panel_name ~= 'mercenary_display' then
                    local display = native_recruitment_display()
                    if not (display and display:Visible(true)) then return end
                end
            end
            guarded(function()
                faction()
                if M.native_enabled then schedule_native_sync(false, event) end
            end)
        end, true)
    end
    core:remove_listener('wh3pt_native_recruit_click')
    core:add_listener('wh3pt_native_recruit_click', 'ComponentLClickUp', function(c)
        if not M.native_enabled or type(c.string) ~= 'string' or substring(c.string, 1, #PREFIX) == PREFIX then return false end
        local display = native_recruitment_display()
        return display and display:Visible(true)
    end, function(c) schedule_native_sync(false, 'native click ' .. tostring(c.string)) end, true)
    core:remove_listener('wh3pt_click')
    core:add_listener('wh3pt_click', 'ComponentLClickUp', function(c)
        return type(c.string) == 'string' and substring(c.string, 1, #PREFIX) == PREFIX
    end, function(c)
        guarded(function()
            local id = substring(c.string, #PREFIX + 1)
            -- A drag ends in a click on the launcher; only a press that stayed put opens it.
            if id == 'open' and views.left_home(views.launcher(), 'launcher') then return end
            views.click(id)
        end)
    end, true)

    core:remove_listener('wh3pt_moved')
    core:remove_listener('wh3pt_ui_destroyed')
    core:add_listener('wh3pt_ui_destroyed', 'UIDestroyed', true, function() views.detach() end, true)
    core:remove_listener('wh3pt_ui_created')
    core:add_listener('wh3pt_ui_created', 'UICreated', true, function()
        guarded(function() if not views.panel() then create_ui() else render() end end)
    end, true)
    core:add_listener('wh3pt_moved', 'ComponentMoved', function(c)
        return c.string == PREFIX .. 'panel' or c.string == PREFIX .. 'open'
    end, function(c)
        guarded(function()
            if c.string == PREFIX .. 'panel' then views.store_point(views.panel(), 'panel')
            else views.store_point(views.launcher(), 'launcher') end
        end)
    end, true)

    core:remove_listener('wh3pt_hotkey')
    core:add_listener('wh3pt_hotkey', 'ShortcutTriggered', function(c)
        return is_toggle_shortcut(c.string)
    end, function() guarded(function() views.click('open') end) end, true)

    -- A Movie pack keeps loading after a game patch, so say so in the panel. Anything
    -- that is not a plain x.y.z version is ignored rather than guessed at.
    local build = STRATEGIC.build
    extra.gear_scan = F.gear_scan({
        model=M, seed=STRATEGIC.ancillaries[1] and STRATEGIC.ancillaries[1].id,
        game=build and build.game or '', callback=player_callback, message=message,
        refresh=function() if views.ui.group=='神器' and not views.ui.search_open then views.refresh() end end,
    })
    M.gear_incompatible=false
    if build and build.game ~= '' and common and common.get_context_value then
        local ok, number = pcall(common.get_context_value, 'CcoGameCore', '', 'BuildNumberShort()')
        local running = ok and type(number) == 'string' and string.match(number, '%d+%.%d+%.%d+')
        if running and running ~= build.game then
            M.gear_incompatible=true
            message('游戏已更新到 ' .. running .. '，请运行安装器重新适配', true)
        end
    end

    -- Last: a failed first render must still leave the launcher and F9 handlers alive.
    extra.gear_scan.request()
    create_ui()
end

cm:add_first_tick_callback(function() guarded(start) end)
-- Returned only for the offline Lua harness; no global game functions are patched.
return {
    manual=manual_battle, income=income_actions, read_model=read_model,
    targets=function() return target_actions end, auto_upgrade=function() return auto_upgrade end,
    auto_skills=function() return auto_skills end, teleport=function() return extra.teleport end,
    ancillaries=function() return extra.ancillaries end, ops=function() return extra.ops end,
    start=start, read=read, apply=apply, clear=clear_all, validate=validate,
    strategic=STRATEGIC, set_resource=set_resource, native_toggle=set_native_recruitment,
    native_select=select_native_regiment, native_sync=schedule_native_sync, native_filter=arrange_native_cards,
    elite_tabs=function() return elite_tabs end,
    regiment_belongs=regiment_belongs_to_faction, resource_interface=resource_interface,
    click=function(id) return views.click(id) end, command=run_command_action, catalog=CATALOG, commands=COMMANDS, pages=PAGES,
    buffs=function() return extra.buffs end, faction_actions=function() return extra.faction end, manual=manual_battle,
    snapshot=snapshot, restore=restore, views=views, model=M,
    layout=function() return views.layout_info() end,
}
