-- Separate battle runtime: campaign Lua and cm do not exist during combat.
local function new_battle_trainer(manager)
    local stopped, started, mode, final_phase = false, false, 'inherit', false
    local magic_on, cooldown_on, ability_wait = false, false, 0
    local magic_caps = {}
    local silence_on, silenced, silence_ready, silence_blocked, silence_removed = false, {}, false, 0, 0
    local restore_pending, restore_tries
    local fatigue_on, fatigue_text, fatigue_tries, fatigue_cleared = false, '', {}, {}
    local campaign_revive_rate
    local magic_ui, cooldown_ui, fatigue_ui, silence_ui
    local general_ui, doctrine_ui, pick_ui, general_line, key_ui, fire_ui
    -- The commander's hotkey is one of the game's own shortcuts: scripts never see raw
    -- keys, only shortcuts by name, on whatever key the player has them.
    local DEFAULT_HOTKEY, HOTKEY_SETTING = 'camera_bookmark_save0', 'wh3pt_general_hotkey'
    local LAUNCHER_TEXT = '◆ 修改器 [F9]'
    local PANEL_KEYS = {script_F9=true, F9=true, f9=true, camera_bookmark_view0=true,
        toggle_stream_pause=true, script_F8=true, F8=true}
    -- What the player sees if the game cannot say which key a shortcut is on.
    local KEY_NAMES = {camera_bookmark_save0='Shift+F9', camera_bookmark_save1='Shift+F10',
        camera_bookmark_save2='Shift+F11', camera_bookmark_save3='Shift+F12',
        camera_bookmark_view1='F10', camera_bookmark_view2='F11', camera_bookmark_view3='F12'}
    local hotkey, capturing, capture_token, flash_token = DEFAULT_HOTKEY, false, 0, 0
    -- A pack that turns friendly fire off starts with shooters ignoring friends. The
    -- player's own choice wins once made, and is kept like the hotkey.
    local FREE_FIRE_SETTING = 'wh3pt_general_free_fire'
    local free_fire = GENERAL_DATA.friendly_fire_off == true
    -- Receiver-side attribute only. Never set invulnerable or the enemy flag.
    local shield = {key='invulnerable_to_effects_ally', on=false, changed={}}
    local controllers = {}
    local tracked, panel, launcher, status_ui, mode_ui = {}, nil, nil, nil, nil
    local ui = {tips={}, meta={}, rendered={}}
    local home_x, home_y, drag_x, drag_y, watch_launcher
    local panel_drag_x, panel_drag_y, panel_settle, panel_hover = nil, nil, 0, false
    local launcher_s, placed, hover, watching, settle, dock_left = 1, false, false, false, 0, 0
    local last_status, status_kind = '复活默认跟随战役开关；仅作用于玩家控制部队', 'ok'
    local substring = string.sub_lua or string.sub
    local byte_fn = string.byte_lua or string.byte
    local BYTES_OK = (function()
        local ok, res = pcall(function()
            local s = '\228\184\173a'
            return #s == 4 and byte_fn(s, 1) == 228 and byte_fn(s, 2) == 184 and byte_fn(s, 4) == 97
                and substring(s, 4, 4) == 'a' and substring(s, 1, 3) == '\228\184\173'
        end)
        return ok and res == true
    end)()
    local function utf8_chars(text)
        local chars = {}
        if BYTES_OK then
            local i, n = 1, #text
            while i <= n do
                local c = byte_fn(text, i)
                local len = (c < 0x80 and 1) or (c >= 0xF0 and 4) or (c >= 0xE0 and 3) or (c >= 0xC0 and 2) or 1
                chars[#chars + 1] = substring(text, i, math.min(n, i + len - 1))
                i = i + len
            end
            return chars
        end
        local ok = pcall(function()
            for ch in string.gmatch(text, '[%z\1-\127\192-\253][\128-\191]*') do chars[#chars + 1] = ch end
        end)
        if ok and table.concat(chars) == text then return chars end
        return nil
    end
    local function comp_key(u)
        if not u then return nil end
        local ok, id = pcall(function() return u:Id() end)
        return (ok and type(id) == 'string' and id ~= '') and id or u
    end
    local function measure_text_dims(u)
        local ok_fn, fn = pcall(function() return u.TextDimensions end)
        if not ok_fn or not fn then return nil end
        local ok, tw, th, lines = pcall(fn, u)
        if not ok or type(tw) ~= 'number' or tw <= 0 then return nil end
        return tw, (type(th) == 'number' and th or nil), (type(lines) == 'number' and lines or nil)
    end
    local function set_help(u, tip)
        if not u then return end
        ui.tips[comp_key(u)] = tip
        pcall(function() if u.SetTooltipText then u:SetTooltipText(tip, true) end end)
    end
    local function fit_text(u, text, state)
        if not u then return end
        text = tostring(text == nil and '' or text)
        if state then pcall(function() if u.SetState then u:SetState(state) end end) end
        local key = comp_key(u)
        local ok_fit = pcall(function()
            local m = ui.meta[key]
            if not m then
                u:SetStateText(text)
                if ui.tips[key] and u.SetTooltipText then u:SetTooltipText(ui.tips[key], true) end
                return
            end
            local inner_w = math.max(1, m.w - 2 * math.floor((m.kind == 'button' and 4 or 1) * launcher_s))
            local function fits(candidate)
                u:SetStateText(candidate)
                if candidate == '' then return true end
                local tw, th, lines = measure_text_dims(u)
                if tw then
                    local one = (not lines or lines <= 1) and (not th or th < m.font * launcher_s * 2)
                    return tw <= inner_w and one
                end
                local chars, units_w = utf8_chars(candidate), 0
                if chars then
                    for _, ch in ipairs(chars) do
                        local n = #ch
                        units_w = units_w + ((n >= 3 and 1.0) or (n == 2 and 0.7) or 0.62)
                    end
                else
                    units_w = #candidate * 0.62
                end
                return units_w * m.font * launcher_s <= inner_w
            end
            local truncated = false
            if not fits(text) then
                local chars = utf8_chars(text)
                if chars and #chars >= 2 then
                    local lo, hi, best = 0, #chars - 1, 0
                    while lo <= hi do
                        local mid = math.floor((lo + hi) / 2)
                        if fits(table.concat(chars, '', 1, mid) .. '…') then best, lo = mid, mid + 1 else hi = mid - 1 end
                    end
                    u:SetStateText(table.concat(chars, '', 1, best) .. '…')
                    truncated = true
                end
            end
            if u.SetTooltipText then
                local help = ui.tips[key]
                if truncated then
                    u:SetTooltipText(help and (text .. '\n\n' .. help) or text, true)
                elseif help then
                    u:SetTooltipText(help, true)
                elseif m.auto_tip then
                    u:SetTooltipText(text, true)
                end
            end
        end)
        if not ok_fit then pcall(function() u:SetStateText(text) end) end
    end
    local function sync_state(u, state)
        if not u or not state or not u.SetState then return end
        local ok_s, cur_s = pcall(function() return u.CurrentState and u:CurrentState() end)
        if ok_s and cur_s == state then return end
        pcall(function() u:SetState(state) end)
    end
    local function sync_button(u, text, state)
        if not u then return end
        local key = comp_key(u)
        local last = key and ui.rendered[key]
        local ok_s, cur_s = pcall(function() return u.CurrentState and u:CurrentState() end)
        local ok_t, cur_t = pcall(function() return u.GetStateText and u:GetStateText() end)
        local state_ok = ok_s and (cur_s == state
            or (state == 'active' and (cur_s == 'hover' or cur_s == 'down'))
            or cur_s == state .. '_hover' or cur_s == state .. '_down')
        if state_ok and ok_t and last and last.text == text and last.state == state and cur_t == last.shown then
            return
        end
        fit_text(u, text, state)
        local ok_shown, shown = pcall(function() return u.GetStateText and u:GetStateText() end)
        if key then ui.rendered[key] = {text=text, state=state, shown=ok_shown and shown or text} end
    end
    local rate = {0.01, 0.05, 0.125, 0.25}
    -- fatigue_state() values with a stat penalty. Anything else is left alone.
    local fatigued = {threshold_active=true, threshold_winded=true, threshold_tired=true,
        threshold_very_tired=true, threshold_exhausted=true}
    local api = {}
    local general, buffs, quick
    local function allowed()
        return not stopped and not manager:is_multiplayer() and not manager:is_replay()
    end
    local function log(text)
        local logger = type(ModLog) == 'function' and ModLog or out
        logger('[WH3PT battle] ' .. text)
    end
    local function sync_status_ui()
        if ui.status_dot then
            ui.status_dot:SetState(status_kind == 'danger' and 'danger_dot'
                or status_kind == 'busy' and 'busy_dot' or 'ok_dot')
        end
        if status_ui then
            fit_text(status_ui, last_status, status_kind == 'danger' and 'danger'
                or status_kind == 'busy' and 'accent_sm' or 'muted')
        end
    end
    local function report(text, kind)
        last_status = text
        status_kind = kind or 'ok'
        sync_status_ui()
        log(text)
    end
    local function guard(fn)
        local ok, err = pcall(fn)
        if not ok then report('操作失败：' .. tostring(err), 'danger') end
        return ok
    end
    local function units()
        local result = {}
        local armies = manager:get_player_alliance():armies()
        for a = 1, armies:count() do
            local list = armies:item(a):units()
            for i = 1, list:count() do
                local u = list:item(i)
                -- Under the game's AI a unit stops reading as the player's.
                if u:is_player_controlled() or general.owns(u) then result[#result + 1] = u end
            end
        end
        return result
    end
    -- Read-only phase snapshots, independent of AI General. The drop command's
    -- availability is diagnostic only, not proof that equipment is attached.
    local siege_log, logged_refresh, vanguard_status = nil, false, 'unknown'
    local function siege_snapshot(event)
        if not siege_log then return end
        pcall(function()
            local time = manager:time_elapsed_ms()
            siege_log.add(time, event, 'when', os.date('%Y-%m-%d %H:%M:%S'), 'version', GENERAL_DATA.version,
                'type', manager:battle_type(), 'cooldown', cooldown_on, 'quick', quick and quick.enabled or false,
                'general', general.mode(), 'vigour', fatigue_on, 'conflict', manager:is_conflict_phase(),
                'trainer_vanguard', vanguard_status)
            for _, u in ipairs(units()) do
                if u:is_deployed() and u:number_of_men_alive() > 0 then
                    local ok, drop = pcall(function() return u:can_use_behaviour('drop_siege_equipment') end)
                    siege_log.add(time, 'unit', 'id', u:unique_ui_id(), 'key', u:type(),
                        'can_drop', ok and tostring(drop) or 'unknown', 'vanguard', u:has_attribute('guerrilla_deploy'),
                        'active', next(u:owned_non_passive_special_abilities()) ~= nil)
                end
            end
            siege_log.save()
        end)
    end
    local GENERAL_MODES = {off='关', all='全军', no_lord='除主将外', reinforcements='仅援军'}
    local GENERAL_DOCTRINES = {auto='自动', attack='进攻', hold='固守', native='原生 AI'}
    local function shortcut_text(key)
        local ok, text = pcall(function() return common.get_localised_string('shortcut_localisation_onscreen_' .. key) end)
        return ok and type(text) == 'string' and text ~= '' and text or nil
    end
    local function hotkey_name(key)
        local ok, text = pcall(function()
            return common.get_context_value('CcoBattleRoot', '', 'ShortcutKey("' .. key .. '")')
        end)
        if ok and type(text) == 'string' and text ~= '' then return text end
        return KEY_NAMES[key] or shortcut_text(key) or key
    end
    local function ai_active()
        if general.mode() ~= 'off' or capturing then return true end
        local ok, list = pcall(units)
        if ok and list then
            for _, u in ipairs(list) do
                if general.managed(u:unique_ui_id()) then return true end
            end
        end
        return false
    end
    local function sync_ai_card()
        local lit = ai_active()
        if ui.card_ai then ui.card_ai:SetState(lit and 'enabled' or 'active') end
        if ui.sec_ai then ui.sec_ai:SetState(lit and 'accent_sm' or 'section') end
    end
    local function sync_magic_card()
        if ui.shield then
            local pending = not shield.on and next(shield.changed) ~= nil
            local state = pending and '待恢复' or (shield.on and '开' or '关')
            sync_button(ui.shield, (pending and '友伤防护：' or '友伤防护（试验）：') .. state, pending and 'danger' or (shield.on and 'enabled' or 'active'))
        end
        if ui.army_refresh then
            local enabled = quick and quick.enabled
            local title = quick and not quick.standby and '军队额外快充' or '军队技能刷新'
            sync_button(ui.army_refresh, title .. '：' .. (enabled and '开' or '关'), enabled and 'enabled' or 'active')
            ui.army_refresh:SetDisabled(not quick or final_phase or stopped)
        end
        local lit = magic_on or cooldown_on or silence_on or free_fire or shield.on or (quick and quick.enabled)
        sync_state(ui.card_magic, lit and 'enabled' or 'active')
        sync_state(ui.sec_magic, lit and 'accent_sm' or 'section')
    end
    -- Reacquire handles each pass. Keep only changes made by this battle.
    function shield.sync()
        local found, count, failed = {}, 0, 0
        local armies = manager:get_player_alliance():armies()
        for a = 1, armies:count() do
            local list = armies:item(a):units()
            for i = 1, list:count() do
                local u = list:item(i)
                local id = u:unique_ui_id()
                found[id] = true
                local live = (not u.is_deployed or u:is_deployed()) and (not u.number_of_men_alive or u:number_of_men_alive() > 0)
                local protect = shield.on and live and (u:is_player_controlled() or (general.owns(u) and general.managed(id)))
                if protect or shield.changed[id] then
                    local ok = pcall(function()
                        local prior = u:has_attribute(shield.key)
                        assert(type(prior) == 'boolean')
                        if prior ~= protect then
                            if protect then shield.changed[id] = true end
                            u:set_stat_attribute(shield.key, protect)
                            assert(u:has_attribute(shield.key) == protect)
                        end
                        if not protect then shield.changed[id] = nil end
                    end)
                    if not ok then failed = failed + 1
                    elseif protect then count = count + 1 end
                end
            end
        end
        for id in pairs(shield.changed) do
            if not found[id] then shield.changed[id] = nil end
        end
        return count, failed
    end
    function shield.update(clicked)
        if clicked then shield.on = not shield.on and not next(shield.changed) end
        local ok, count, failed = pcall(shield.sync)
        if not ok or (clicked and (failed > 0 or (shield.on and count == 0))) or (not clicked and failed > 0 and count == 0) then
            shield.on = false
            pcall(shield.sync)
            report(next(shield.changed) and '友伤防护恢复失败，请再点一次重试' or '友伤防护未通过回读，已停用', 'danger')
        elseif failed > 0 then
            report('部分部队友伤防护回读异常，稍后重试', 'busy')
        elseif clicked then
            if GENERAL_DATA.friendly_fire_off then
                report((shield.on and '防护开' or '防护关') .. '，全局弹道或友伤模块仍影响双方', 'busy')
            else
                report(shield.on and ('我方 ' .. count .. ' 队属性已确认，防护范围待实测') or '本场友伤防护已关闭')
            end
        end
        sync_magic_card()
    end
    local function player_supplies()
        local total, found = 0, false
        local ok = pcall(function()
            local armies = manager:get_player_alliance():armies()
            for i = 1, armies:count() do
                local army = armies:item(i)
                if army:is_player_controlled() and type(army.has_currency) == 'function'
                        and army:has_currency('supplies_currency') then
                    local amt = army:currency_amount('supplies_currency')
                    if type(amt) == 'number' then
                        total = total + amt
                        found = true
                    end
                end
            end
        end)
        return (ok and found) and total or nil
    end
    local function update_supply_section()
        local lit = mode == 'on' or (mode == 'inherit' and (campaign_revive_rate or 0) > 0)
        if mode_ui then
            local st = mode == 'on' and 'enabled' or mode == 'inherit' and 'accent' or 'active'
            fit_text(mode_ui, '持续复活：' .. ({inherit='跟随战役', on='开', off='关'})[mode], st)
        end
        if ui.card_supply then ui.card_supply:SetState(lit and 'enabled' or 'active') end
        if ui.sec_supply then
            local supplies = player_supplies()
            local header = '兵力与补给'
            if supplies ~= nil then
                local ok_bt, bt = pcall(function() return manager:battle_type() end)
                local non_siege = ok_bt and (bt == 'survival' or bt == 'domination')
                header = header .. (non_siege and ' · 补给 ' or ' · 守城补给 ') .. tostring(math.floor(supplies + 0.5))
                if not non_siege and type(GENERAL_DATA.siege_supply_rate) == 'number' then
                    local r = GENERAL_DATA.siege_supply_rate
                    local r_txt = (r % 1 == 0) and tostring(math.floor(r)) or tostring(r)
                    header = header .. ' (' .. r_txt .. 'x)'
                end
            end
            fit_text(ui.sec_supply, header, lit and 'accent_sm' or 'section')
        end
    end
    local function update_hotkey_button()
        if key_ui then
            fit_text(key_ui, capturing and '按下新快捷键…' or '快捷键：' .. hotkey_name(hotkey),
                capturing and 'enabled' or 'active')
        end
        sync_ai_card()
    end
    local function update_general_buttons()
        if general_ui then
            fit_text(general_ui, 'AI 将军：' .. GENERAL_MODES[general.mode()],
                general.mode() == 'off' and 'active' or 'enabled')
        end
        if doctrine_ui then fit_text(doctrine_ui, '战术：' .. GENERAL_DOCTRINES[general.doctrine()], 'active') end
        if fire_ui then
            fit_text(fire_ui, '远程无视友军：' .. (free_fire and '开' or '关'), free_fire and 'enabled' or 'active')
        end
        if general_line then fit_text(general_line, general.status(), 'hint') end
        sync_magic_card()
        sync_ai_card()
    end
    local function update_magic_buttons()
        if magic_ui then sync_button(magic_ui, '无限魔法之风：' .. (magic_on and '开' or '关'), magic_on and 'enabled' or 'active') end
        if cooldown_ui then sync_button(cooldown_ui, '技能无冷却无限次数：' .. (cooldown_on and '开' or '关'), cooldown_on and 'enabled' or 'active') end
        if silence_ui then sync_button(silence_ui, '禁止敌方技能与召唤：' .. (silence_on and '开' or '关'), silence_on and 'enabled' or 'active') end
        sync_magic_card()
    end
    local function read_max_wind()
        if not common or not common.get_context_value then return nil end
        local ok, v = pcall(common.get_context_value, 'CcoBattleRoot', '', 'PlayerArmyContext.WindsOfMagicPoolContext.MaxWind')
        if ok and type(v) == 'number' and v >= 0 and v < 1000000 then return v end
        return nil
    end
    local function army_has_magic(army, current, reserve, cap)
        if cap ~= nil and cap <= 0 and current == 0 and reserve == 0 then return false end
        if current == 0 and reserve == 0 then
            local list = army:units()
            local checked, has_caster = false, false
            for i = 1, list:count() do
                local u = list:item(i)
                if type(u.can_use_magic) == 'function' then
                    checked = true
                    local ok, can = pcall(function() return u:can_use_magic() end)
                    if ok and can == true then has_caster = true; break end
                end
            end
            if checked and not has_caster then return false end
        end
        return true
    end
    local function refill_magic()
        local affected = 0
        local player_armies = {}
        local armies = manager:get_player_alliance():armies()
        for i = 1, armies:count() do
            local army = armies:item(i)
            if army:is_player_controlled() then player_armies[#player_armies + 1] = army end
        end
        local primary_max_wind = read_max_wind()
        local ok_pa, primary_army = pcall(function() return manager.get_player_army and manager:get_player_army() end)
        local primary_id = ok_pa and primary_army and primary_army.unique_id and primary_army:unique_id() or nil
        for _, army in ipairs(player_armies) do
            local current, reserve = army:winds_of_magic_current(), army:winds_of_magic_reserve()
            assert(type(current) == 'number' and current >= 0 and current < 1000000
                and type(reserve) == 'number' and reserve >= 0 and reserve < 1000000, '魔法池读取异常')
            local army_id = army:unique_id()
            local cap = (primary_max_wind ~= nil and ((primary_id ~= nil and primary_id == army_id) or (#player_armies == 1 and primary_id == nil)))
                and primary_max_wind or magic_caps[army_id]
            if army_has_magic(army, current, reserve, cap) then
                -- Direct addition cannot drain reserves. Never reduce higher
                -- pools provided by the game, other effects or storm battles,
                -- and respect armies whose reserve cap (MaxWind) is under 100.
                local reserve_target = cap ~= nil and math.min(100, cap) or 100
                local current_target = (cap ~= nil and cap > 0) and math.min(30, cap) or 30
                if reserve < reserve_target then army:modify_winds_of_magic_reserve(reserve_target - reserve) end
                if current < current_target then army:modify_winds_of_magic_current(current_target - current, true) end
                local after_current, after_reserve = army:winds_of_magic_current(), army:winds_of_magic_reserve()
                local current_ok = after_current >= math.max(current_target, current) - 0.01
                local reserve_ok = after_reserve >= math.max(reserve_target, reserve) - 0.01
                if current_ok and not reserve_ok and after_reserve >= reserve - 0.01
                    and (after_reserve > reserve + 0.01
                        or (current < current_target and after_current > current + 0.01)
                        or after_reserve >= 30) then
                    magic_caps[army_id] = after_reserve
                    reserve_ok = true
                end
                assert(current_ok and reserve_ok, '魔法池补充回读未达到目标')
                affected = affected + 1
            end
        end
        return affected
    end
    -- An issued order can implicitly take script control. Always release,
    -- even if an order throws; never halt or move units.
    local function command(u, orders)
        local army = u:army()
        local id = army:unique_id()
        local uc = controllers[id]
        if not uc then uc = army:create_unit_controller(); controllers[id] = uc end
        local was_planned = general and general.planned and general.planned(u)
        uc:clear_all()
        local added, add_err = pcall(function() uc:add_units(u) end)
        if not added then
            pcall(function() uc:release_control(); uc:clear_all() end)
            if was_planned then general.unplanned(u) end
            local msg = tostring(add_err)
            if string.find(msg, 'another group', 1) or string.find(msg, 'locked group', 1) then
                return false
            end
            error(add_err)
        end
        local ok, err = pcall(function() orders(uc) end)
        local released, release_err = pcall(function() uc:release_control(); uc:clear_all() end)
        -- release_control strips a unit from ai_unit_planner too; mark it unplanned so
        -- sync_native re-adds it on the next commander tick instead of leaving it idle.
        if was_planned then general.unplanned(u) end
        if not released then error(release_err) end
        if not ok then error(err) end
        return true
    end
    -- Every ability the player can trigger, spells included. The can_perform
    -- check is useless here: it stays true with no uses left (see CA's Malakai
    -- bomb reload), so availability cannot be read and everything is reset.
    -- Units currently handed to ai_unit_planner are skipped so release_control
    -- does not tear them out of the native planner every 0.5 s.
    local function refresh_abilities()
        local requested = 0
        for _, u in ipairs(units()) do
            if u:is_deployed() and u:number_of_men_alive() > 0 and not (general and general.planned(u)) then
                local abilities = {}
                for _, key in pairs(u:owned_non_passive_special_abilities()) do abilities[#abilities + 1] = key end
                if #abilities > 0 then
                    command(u, function(uc)
                        for _, key in ipairs(abilities) do
                            uc:reset_ability_cooldown(key)
                            uc:reset_ability_number_of_uses(key)
                            requested = requested + 1
                        end
                    end)
                end
            end
        end
        return requested
    end
    -- Disabling works per unit, so walking the enemy alliance cannot reach the player
    -- or an allied army. battle:disable_all_abilities would take theirs as well.
    local function silence_unit(entry, u)
        local blocked = 0
        local function block(key)
            if entry.keys[key] then return end
            u:disable_special_ability(key, true)
            entry.keys[key] = true
            blocked = blocked + 1
        end
        for _, key in pairs(u:owned_non_passive_special_abilities()) do block(key) end
        for _, key in pairs(u:owned_passive_special_abilities()) do
            if ENEMY_SUMMONS.passives[key] then block(key) end
        end
        return blocked
    end
    -- Army abilities belong to no unit and nothing disables them, so what they summon
    -- is removed on arrival. Many summons are ordinary unit types: only a unit that
    -- joins after the first pass counts, and a reinforcement army is a real arrival.
    local function visit_enemy_units(visit)
        local armies = manager:get_non_player_alliance():armies()
        for a = 1, armies:count() do
            local army = armies:item(a)
            local list = army:units()
            for i = 1, list:count() do visit(list:item(i), army) end
        end
    end
    local function silence_enemy()
        visit_enemy_units(function(u, army)
            if u:is_player_controlled() then return end
            local id = u:unique_ui_id()
            local entry = silenced[id]
            if not entry then
                entry = {keys={}, summon=silence_ready and not army:is_reinforcement_army()
                    and ENEMY_SUMMONS.units[u:type()] == true}
                silenced[id] = entry
            end
            silence_blocked = silence_blocked + silence_unit(entry, u)
            if entry.summon and u:number_of_men_alive() > 0 then
                local killed = command(u, function(uc) uc:kill() end)
                if killed and not entry.removed then
                    entry.removed = true
                    silence_removed = silence_removed + 1
                end
            end
        end)
        silence_ready = true
    end
    local function restore_abilities(pending, tries)
        local remaining, failed = {}, 0
        -- Reacquire live units from the alliance. Never dereference an old
        -- handle after its army has left the battlefield.
        local function restore_unit(u)
            local id = u:unique_ui_id()
            local entry = pending[id]
            if not entry or u:is_player_controlled() or u:number_of_men_alive() == 0 then return end
            for key in pairs(entry.keys) do
                if not pcall(function() u:disable_special_ability(key, false) end) then
                    remaining[id] = remaining[id] or {keys={}}
                    remaining[id].keys[key] = true
                    failed = failed + 1
                end
            end
        end
        local scanned = pcall(visit_enemy_units, function(u)
            if not pcall(restore_unit, u) then failed = failed + 1 end
        end)
        if not scanned then remaining, failed = pending, math.max(1, failed) end
        restore_pending = tries > 1 and next(remaining) and remaining or nil
        restore_tries = tries - 1
        return failed
    end
    local function release_enemy()
        local pending = silenced
        silenced, silence_ready, silence_blocked, silence_removed = {}, false, 0, 0
        return restore_abilities(pending, 3)
    end
    -- Perfect vigour freezes fatigue at whatever a stance or ritual started the
    -- battle with, so bring that down once. If the freeze also blocks this call,
    -- lift the attribute for one pass. 0.01: the API divides by it, 0 is forbidden.
    local function clear_fatigue()
        local cleared, stuck = 0, 0
        for _, u in ipairs(units()) do
            local key = u:unique_ui_id()
            local tries = fatigue_tries[key] or 0
            if tries == 2 then u:set_stat_attribute('fatigue_immune', true) end
            if not fatigued[u:fatigue_state()] then
                if tries > 0 then fatigue_cleared[key] = true end
                fatigue_tries[key] = nil
            elseif tries >= 2 then
                fatigue_tries[key] = 3
                stuck = stuck + 1
            elseif u:is_deployed() and u:number_of_men_alive() > 0 then
                if tries == 1 then u:set_stat_attribute('fatigue_immune', false) end
                fatigue_tries[key] = tries + 1
                command(u, function(uc) uc:change_fatigue_amount(0.01) end)
            end
            if fatigue_cleared[key] then cleared = cleared + 1 end
        end
        return cleared, stuck
    end
    local function show_fatigue(text)
        fatigue_text = text
        if fatigue_ui then fit_text(fatigue_ui, text, 'hint') end
    end
    function api.fatigue_tick()
        if not allowed() or not fatigue_on or not manager:is_conflict_phase() then return end
        local ok, cleared, stuck = pcall(clear_fatigue)
        if not ok then
            fatigue_on = false
            show_fatigue('清除疲劳已暂停')
            report('清除疲劳已暂停：' .. tostring(cleared), 'danger')
            return
        end
        show_fatigue('疲劳已清 ' .. cleared .. '队' .. (stuck > 0 and ' · 未清 ' .. stuck .. '队' or ''))
        return cleared, stuck
    end
    function api.silence_tick()
        if not allowed() then return end
        if not silence_on then
            if restore_pending and restore_abilities(restore_pending, restore_tries) == 0 then
                report('禁止敌方技能：已关闭')
            end
            return
        end
        local before = silence_blocked + silence_removed
        local ok, err = pcall(silence_enemy)
        if not ok then
            silence_on = false
            release_enemy()
            update_magic_buttons()
            report('禁止敌方技能已暂停：' .. tostring(err), 'danger')
        elseif silence_blocked + silence_removed ~= before then
            report('已禁敌方技能 ' .. silence_blocked .. ' 项 · 清除召唤 ' .. silence_removed .. ' 队')
        end
    end
    -- is_deployed() can be true while the player is still arranging the army.
    -- No controller calls for cooldowns until combat, including manual clicks.
    local function cooldown_ready()
        return final_phase or manager:is_conflict_phase()
    end
    function api.magic_tick()
        if not allowed() then return end
        local armies, abilities = 0, 0
        if magic_on and manager:is_conflict_phase() then
            local ok, result = pcall(refill_magic)
            if ok then armies = result
            else magic_on = false; report('无限魔法之风已暂停：' .. tostring(result), 'danger') end
        end
        if cooldown_on and cooldown_ready() then
            -- Twice a second: this reaches every unit that owns an active ability.
            if ability_wait > 0 then
                ability_wait = ability_wait - 1
            else
                ability_wait = 4
                local ok, result = pcall(refresh_abilities)
                if ok then abilities = result
                else cooldown_on = false; report('技能无冷却无限次数已暂停：' .. tostring(result), 'danger') end
                if siege_log and not logged_refresh and abilities > 0 then
                    logged_refresh = true
                    siege_snapshot('first_reset')
                end
            end
        end
        if panel and (panel:Visible(true) or magic_on or cooldown_on or silence_on or fatigue_on or shield.on) then
            update_magic_buttons()
        end
        return armies, abilities
    end
    local function track(u)
        local key = u:unique_ui_id()
        if not tracked[key] then
            local entry = {rate=0, abilities={}, fallback=false}
            for _, ability in pairs(u:owned_passive_special_abilities()) do
                for index, amount in ipairs(rate) do
                    if ability == 'wh3pt_revive_' .. index then
                        entry.rate = math.max(entry.rate, amount)
                        entry.abilities[#entry.abilities + 1] = ability
                    end
                end
            end
            -- Campaign preference remains authoritative even if native passive
            -- assignment has not reached the battle unit when it is created.
            if campaign_revive_rate ~= nil then entry.rate = campaign_revive_rate end
            tracked[key] = entry
        end
        return tracked[key]
    end
    local function active(entry)
        return mode == 'on' or (mode == 'inherit' and entry.rate > 0)
    end
    local function suppress_native(u, entry, value)
        -- Own only the trainer resurrection passive. Other healing stays intact.
        for _, ability in ipairs(entry.abilities) do
            u:disable_special_ability(ability, value)
        end
    end
    -- A dot on the unit card shows who answers to the commander. Looked up afresh each
    -- time: cards come and go, and a kept handle to a dead one is a crash.
    local function mark_cards()
        local found, cards = pcall(find_uicomponent, core:get_ui_root(), 'battle_orders', 'cards_panel', 'review_DY')
        if not found or not cards then return end
        for i = 0, cards:ChildCount() - 1 do
            local card = UIComponent(cards:Find(i))
            local id = tonumber(card:Id())
            if id then
                local managed = general.managed(id)
                local mark = card:Find('wh3pt_general_mark')
                if managed and not mark then
                    mark = card:CreateComponent('wh3pt_general_mark', 'ui/wh3pt/card')
                end
                if mark then
                    mark = UIComponent(mark)
                    mark:SetVisible(managed)
                    if managed then
                        mark:SetState(general.paused(id) and 'busy_dot' or 'ok_dot')
                        mark:SetCanResizeWidth(true); mark:SetCanResizeHeight(true)
                        mark:Resize(10, 10)
                        mark:SetDockingPoint(3)
                        mark:SetDockOffset(-3, 3)
                    end
                end
            end
        end
    end
    -- The panel is usually shut when a hotkey is used, so the launcher says what happened.
    local function flash(text)
        if not launcher then return end
        flash_token = flash_token + 1
        local token = flash_token
        launcher:SetStateText(text)
        manager:real_callback(function()
            if token == flash_token and not stopped then launcher:SetStateText(LAUNCHER_TEXT) end
        end, 2500, 'wh3pt_battle_flash')
    end
    local function toggle_selected()
        local given, detail = general.toggle_selected()
        local text = given == nil and (detail or '先选中部队') or (given and 'AI 接管 ' or '已收回 ') .. detail .. ' 队'
        report(text)
        flash(text)
        update_general_buttons()
        mark_cards()
    end
    local function stop_capture(text)
        capturing = false
        update_hotkey_button()
        report(text)
    end
    local function start_capture()
        capturing, capture_token = true, capture_token + 1
        local token = capture_token
        update_hotkey_button()
        report('按下想用的快捷键；Esc 或再点一次取消', 'busy')
        manager:real_callback(function()
            if capturing and token == capture_token then guard(function() stop_capture('没等到按键，快捷键未改') end) end
        end, 10000, 'wh3pt_battle_capture')
    end
    local function capture(key)
        if key == 'escape_menu' then return stop_capture('快捷键未改') end
        if PANEL_KEYS[key] then return report('F9 用来开面板，换一个键', 'busy') end
        -- Held camera keys repeat, and each repeat would hand the units back and forth.
        if string.match(key, '^step_') or string.match(key, '^rot_') or string.match(key, '^cam_') then
            return report('这个键用来移动镜头，换一个键', 'busy')
        end
        hotkey = key
        pcall(function() core:svr_save_registry_string(HOTKEY_SETTING, key) end)
        local original = shortcut_text(key)
        stop_capture('快捷键已改为 ' .. hotkey_name(key)
            .. (original and '，原功能「' .. original .. '」也会触发' or ''))
    end
    -- Shift+F9 is also the game's "save camera 1" and F9 its "view camera 1", so the panel
    -- key would throw the camera back to where the last hotkey press left it. Undone here:
    -- disabling either shortcut could silence the event this all depends on.
    local function keep_camera()
        local camera = manager:camera()
        local position, target = camera:position(), camera:target()
        manager:real_callback(function()
            pcall(function() camera:move_to(position, target, 0, false, -1, false) end)
        end, 60, 'wh3pt_battle_keep_camera')
    end
    function api.general_tick()
        if not allowed() then return end
        general.tick()
        update_general_buttons()
        mark_cards()
    end
    function api.tick(full)
        if not allowed() then return end
        local restored, missing, failures, affected = 0, 0, 0, 0
        local seen = {}
        for _, u in ipairs(units()) do
            local key = u:unique_ui_id()
            seen[key] = true
            local ok, err = pcall(function()
                local entry = track(u)
                if not active(entry) then
                    entry.fallback = false
                    suppress_native(u, entry, true)
                    return
                end
                if not u:is_deployed() then
                    suppress_native(u, entry, true)
                    return
                end
                if not entry.fallback or full then
                    suppress_native(u, entry, true)
                end
                affected = affected + 1
                local before = u:number_of_men_alive()
                local hp = u:unary_hitpoints()
                local step = entry.rate > 0 and entry.rate or 0.05
                local delta = full and 1 or math.min(math.max(0, 1 - hp), step)
                local target = full and 1 or math.min(1, hp + step)
                if full or delta > 0 or before < u:initial_number_of_men() then
                    u:heal_hitpoints_unary(delta > 0 and delta or step, true)
                end
                local after = u:number_of_men_alive()
                if after <= before and after < u:initial_number_of_men() and target >= 1 then
                    -- Keep native recovery available if this unit cannot be
                    -- resurrected by the direct engine method (e.g. handlers).
                    entry.fallback = true
                    suppress_native(u, entry, false)
                elseif after > before then
                    entry.fallback = false
                end
                restored = restored + math.max(0, after - before)
                missing = missing + math.max(0, u:initial_number_of_men() - after)
            end)
            if not ok then
                failures = failures + 1
                pcall(function() local entry = track(u); if active(entry) then suppress_native(u, entry, false) end end)
                log(tostring(err))
            end
        end
        for key in pairs(tracked) do
            if not seen[key] then tracked[key] = nil end
        end
        if affected > 0 or failures > 0 then
            last_status = '复活 +' .. restored .. '人 · 缺 ' .. missing .. '人 · 异常 ' .. failures .. '队'
            status_kind = failures > 0 and 'danger' or 'ok'
            sync_status_ui()
            if full then log(last_status) end
        end
        if panel and panel:Visible(true) then update_supply_section() end
        return restored, missing, failures
    end
    function api.action(action)
        assert(allowed(), '战斗已结束，或属于多人/录像模式')
        if action:match('^buff_') then return buffs.click(action) end
        if action == 'army_refresh' then
            if not quick or final_phase then return end
            quick.toggle()
            update_magic_buttons()
            if quick.enabled then
                report('本场已开启，交战后在右侧施放本军支持的技能')
            else
                report(quick.standby and '军队技能刷新已关闭' or '额外快充已关闭，战前原版加成仍生效')
            end
            return
        end
        if action == 'magic' or action == 'cooldown' then
            if action == 'magic' then magic_on = not magic_on else cooldown_on = not cooldown_on; ability_wait = 0 end
            local enabling = action == 'magic' and magic_on or action == 'cooldown' and cooldown_on
            if not enabling then
                update_magic_buttons()
                report((action == 'magic' and '无限魔法之风' or '技能无冷却无限次数') .. '：已关闭')
                return
            end
            if action == 'magic' and not manager:is_conflict_phase() then
                update_magic_buttons()
                report('无限魔法之风：已开启，开战后持续补充')
                return
            end
            if action == 'cooldown' and not cooldown_ready() then
                update_magic_buttons()
                report('技能无冷却无限次数：已开启，开战后持续重置')
                return
            end
            local armies, abilities = api.magic_tick()
            if action == 'magic' and magic_on then
                report(armies > 0 and ('无限魔法之风：持续补充 ' .. armies .. ' 支玩家军队')
                    or '无限魔法之风：已开启（当前军队无可用魔法池）')
            elseif action == 'cooldown' and cooldown_on then report('技能无冷却无限次数：持续重置 ' .. abilities .. ' 项技能')
            end
            return
        end
        if action == 'silence' then
            silence_on = not silence_on
            if silence_on then
                restore_pending = nil
                report('禁止敌方技能：已开启，只作用于敌方')
                api.silence_tick()
            else
                local failed = release_enemy()
                if failed > 0 then report('禁止敌方技能已关闭；' .. tostring(failed) .. ' 项未能恢复', 'danger')
                else report('禁止敌方技能：已关闭') end
            end
            update_magic_buttons()
            return
        end
        if action == 'general' or action == 'doctrine' then
            if action == 'general' then general.cycle_mode() else general.cycle_doctrine() end
            update_general_buttons()
            report(action == 'general' and 'AI 将军：' .. GENERAL_MODES[general.mode()]
                or '战术：' .. GENERAL_DOCTRINES[general.doctrine()])
            return
        end
        if action == 'general_pick' then return toggle_selected() end
        if action == 'shield' then return shield.update(true) end
        if action == 'general_fire' then
            free_fire = not free_fire
            pcall(function() core:svr_save_registry_string(FREE_FIRE_SETTING, free_fire and 'on' or 'off') end)
            update_general_buttons()
            report(free_fire and '远程无视友军已开启，射手不再避开友军附近的目标。实际误伤规则不变。' or '远程无视友军：已关闭，射手恢复避开友军')
            return
        end
        if action == 'general_key' then
            if capturing then return stop_capture('快捷键未改') end
            return start_capture()
        end
        if action == 'mode' then
            mode = mode == 'inherit' and 'on' or mode == 'on' and 'off' or 'inherit'
            update_supply_section()
            report('持续复活：' .. ({inherit='跟随战役设置', on='当前玩家部队开启', off='关闭'})[mode])
            return
        end
        assert(action == 'revive' or action == 'heal' or action == 'ammo', '未知战斗操作')
        local snapshots, failures = {}, 0
        for _, u in ipairs(units()) do
            local ok, err = pcall(function()
                if not u:is_deployed() then return end
                local snap = {u=u, men=u:number_of_men_alive(), hp=u:unary_hitpoints()}
                if action == 'ammo' then
                    if u:starting_ammo() <= 0 then return end
                    snap.ammo = u:ammo_left()
                    u:set_current_ammo_unary(1)
                else
                    u:heal_hitpoints_unary(1, action == 'revive')
                end
                snapshots[#snapshots + 1] = snap
            end)
            if not ok then failures = failures + 1; log(tostring(err)) end
        end
        report('已请求操作，正在回读实际人数/状态', 'busy')
        manager:callback(function()
            if not allowed() then return end
            guard(function()
                local restored, missing, changed = 0, 0, 0
                for _, snap in ipairs(snapshots) do
                    local u = snap.u
                    local after = u:number_of_men_alive()
                    restored = restored + math.max(0, after - snap.men)
                    missing = missing + math.max(0, u:initial_number_of_men() - after)
                    if action == 'ammo' then
                        if u:ammo_left() > snap.ammo then changed = changed + 1 end
                    elseif u:unary_hitpoints() > snap.hp or after > snap.men then changed = changed + 1 end
                end
                report('变化' .. changed .. '队 · 复活+' .. restored .. ' · 缺' .. missing .. ' · 异常' .. failures,
                    failures > 0 and 'danger' or 'ok')
            end)
        end, 100, 'wh3pt_battle_readback')
    end
    -- The panel hangs under the launcher unless dragged independently by the player.
    local function place_panel()
        local w, h = core:get_ui_root():Dimensions()
        local pw, ph = panel:Dimensions()
        local tx, ty
        if ui.panel_placed and ui.panel_x and ui.panel_y then
            tx = math.floor(math.max(0, math.min(w - pw, ui.panel_x)))
            ty = math.floor(math.max(0, math.min(h - ph, ui.panel_y)))
        else
            local lw, lh = launcher:Dimensions()
            local below = home_y + lh + 4
            tx = math.floor(math.max(0, math.min(w - pw, home_x + lw - pw)))
            ty = math.floor(below + ph <= h and below or math.max(0, home_y - ph - 4))
        end
        ui.panel_home_x, ui.panel_home_y = tx, ty
        panel:MoveTo(tx, ty)
    end
    local function toggle_panel()
        if not panel then return end
        local open = panel:Visible(true)
        if not open then
            place_panel()
            update_magic_buttons()
            update_general_buttons()
            update_supply_section()
        end
        panel:SetVisible(not open)
    end
    function api.shortcut(key)
        if stopped then return end
        if capturing then
            if PANEL_KEYS[key] and hotkey == DEFAULT_HOTKEY then pcall(keep_camera) end
            return capture(key)
        end
        if PANEL_KEYS[key] then
            toggle_panel()
            if hotkey == DEFAULT_HOTKEY then pcall(keep_camera) end
        elseif key == hotkey and allowed() then
            toggle_selected()
        end
    end
    -- Until the player places it the launcher sits left of the bar behind the speed
    -- buttons, which reaches further than the radar. Only the bar's size is read:
    -- the HUD slides in from off screen, so its position means nothing at first.
    local function dock_launcher()
        if placed or not launcher then return end
        local root = core:get_ui_root()
        local w = root:Dimensions()
        local lw = launcher:Dimensions()
        local found, bar = pcall(find_uicomponent, root, 'hud_battle', 'radar_holder', 'bar_small_top')
        local clear = found and bar and bar:Dimensions() or 400 * launcher_s
        local x = math.floor(math.max(0, w - clear - 8 * launcher_s - lw))
        if x ~= home_x then
            launcher:MoveTo(x, home_y)
            home_x = x
            place_panel()
        end
    end
    -- The HUD is still settling when the battle script starts, so look again for a while.
    local function keep_docking()
        local running = dock_left > 0
        dock_left = 10
        if running then return end
        local function tick()
            if stopped or placed or dock_left <= 0 then dock_left = 0; return end
            dock_left = dock_left - 1
            guard(dock_launcher)
            manager:real_callback(tick, 1000, 'wh3pt_battle_dock')
        end
        tick()
    end
    -- A drag ends in a click; only a press that stayed put opens the panel.
    local function drop_launcher()
        local x, y = launcher:Position()
        if drag_x then x, y = drag_x, drag_y end
        drag_x, drag_y, settle = nil, nil, 5
        if math.abs(x - home_x) + math.abs(y - home_y) <= 6 then return false end
        home_x, home_y, placed = x, y, true
        ui.panel_placed, ui.panel_x, ui.panel_y = false, nil, nil
        core:svr_save_string('wh3pt_battle_launcher', math.floor(x) .. ',' .. math.floor(y))
        core:svr_save_string('wh3pt_battle_panel', '')
        place_panel()
        return true
    end
    -- Runs only around the mouse: a timer must not outlive the UI it reads.
    local function start_watching()
        if watching or stopped or not launcher then return end
        watching = true
        manager:real_callback(function() guard(watch_launcher) end, 100, 'wh3pt_battle_watch')
    end
    -- The engine hands a dropped button back to where the drag began, as it does with
    -- unit cards, so follow the drag and hold the button where it was let go.
    local function drop_panel()
        if not panel then return end
        local x, y = panel:Position()
        if panel_drag_x then x, y = panel_drag_x, panel_drag_y end
        panel_drag_x, panel_drag_y, panel_settle = nil, nil, 5
        if ui.panel_home_x and math.abs(x - ui.panel_home_x) + math.abs(y - ui.panel_home_y) <= 6 then return end
        local w, h = core:get_ui_root():Dimensions()
        local pw, ph = panel:Dimensions()
        local cx = math.floor(math.max(0, math.min(w - pw, x)))
        local cy = math.floor(math.max(0, math.min(h - ph, y)))
        panel:MoveTo(cx, cy)
        ui.panel_placed, ui.panel_x, ui.panel_y = true, cx, cy
        ui.panel_home_x, ui.panel_home_y = cx, cy
        core:svr_save_string('wh3pt_battle_panel', cx .. ',' .. cy)
    end
    watch_launcher = function()
        watching = false
        if stopped then return end
        if launcher:IsDragged() then
            drag_x, drag_y = launcher:Position()
        else
            if drag_x then drop_launcher() end
            if settle > 0 then
                settle = settle - 1
                local x, y = launcher:Position()
                if x ~= home_x or y ~= home_y then launcher:MoveTo(home_x, home_y) end
            end
        end
        if panel and panel:Visible(true) then
            if panel.IsDragged and panel:IsDragged() then
                panel_drag_x, panel_drag_y = panel:Position()
            else
                if panel_drag_x then drop_panel() end
                if panel_settle > 0 and ui.panel_home_x and ui.panel_home_y then
                    panel_settle = panel_settle - 1
                    local px, py = panel:Position()
                    if px ~= ui.panel_home_x or py ~= ui.panel_home_y then
                        panel:MoveTo(ui.panel_home_x, ui.panel_home_y)
                    end
                end
            end
        else
            panel_drag_x, panel_drag_y, panel_settle, panel_hover = nil, nil, 0, false
        end
        if hover or panel_hover or drag_x or panel_drag_x or settle > 0 or panel_settle > 0 then
            start_watching()
        end
    end
    function api.ui()
        if panel or not allowed() then return end
        local root = core:get_ui_root()
        local w, h = root:Dimensions()
        -- Same probe as the campaign panel: these ten glyphs measure 140 at 100%.
        local measured, ratio = pcall(function()
            local probe = UIComponent(root:CreateComponent('wh3pt_battle_probe', 'ui/wh3pt/label'))
            local read, width = pcall(function()
                probe:SetCanResizeWidth(true); probe:SetCanResizeHeight(true)
                probe:Resize(math.max(800, w), 80)
                probe:SetState('probe')
                probe:SetStateText('战锤修改器界面校准用')
                return (probe:TextDimensions())
            end)
            probe:Destroy()
            assert(read and type(width) == 'number' and width > 0)
            return width / 140
        end)
        local s = math.max(1, math.min(2, measured and ratio or math.min(w / 1280, h / 720)))
        local ox, oy = 0, 0
        local normal, collecting = {}, false
        local function make(parent, id, template, dx, dy, width, height, text, state, font_px, auto_tip)
            local comp_id = 'wh3pt_battle_' .. id
            local path = template == 'input' and 'ui/common ui/text_box' or 'ui/wh3pt/' .. template
            local c = UIComponent(parent:CreateComponent(comp_id, path))
            if collecting then normal[#normal+1] = c end
            c:SetDockingPoint(0)
            if c.SetDockOffset then c:SetDockOffset(0, 0) end
            c:SetCanResizeWidth(true); c:SetCanResizeHeight(true)
            local rw, rh = math.floor(width * s), math.floor(height * s)
            c:Resize(rw, rh)
            if template == 'input' and c.ResizeCurrentStateImage then
                pcall(function() c:ResizeCurrentStateImage(0,rw,rh) end)
            end
            c:MoveTo(math.floor(ox + dx * s), math.floor(oy + dy * s))
            if template ~= 'input' then pcall(function() c:SetState(state or 'active') end) end
            if template == 'button' or template == 'label' then
                ui.meta[comp_id] = {kind=template, w=rw, h=rh, font=font_px or 12, auto_tip=auto_tip == true}
            end
            if text then fit_text(c, text, state or 'active') end
            c:PropagatePriority(210)
            return c
        end
        local lw, lh = 112, 26
        local saved_x, saved_y = string.match(core:svr_load_string('wh3pt_battle_launcher') or '', '^(%d+),(%d+)$')
        local saved_px, saved_py = string.match(core:svr_load_string('wh3pt_battle_panel') or '', '^(%d+),(%d+)$')
        launcher_s, placed = s, saved_x ~= nil
        if quick and not guard(function() quick.bind(make,root,w/s,h/s,fit_text,set_help) end) then
            guard(quick.stop)
            quick=nil
        end
        ui.panel_placed = saved_px ~= nil
        ui.panel_x, ui.panel_y = tonumber(saved_px), tonumber(saved_py)
        local default_x = math.max(0, w - 400 * s - 8 * s - lw * s)
        ox = math.max(0, math.min(w - lw * s, tonumber(saved_x) or default_x))
        oy = math.max(0, math.min(h - lh * s, tonumber(saved_y) or 6 * s))
        if not launcher then
            launcher = make(root, 'open', 'button', 0, 0, lw, lh, LAUNCHER_TEXT, 'accent', 12)
        end
        home_x, home_y = launcher:Position()
        if launcher.SetMoveable then pcall(function() launcher:SetMoveable(true) end) end
        local p = make(root, 'panel', 'card', 0, 0, 368, 372, '', 'panel_bg')
        p:SetVisible(false)
        if p.SetMoveable then pcall(function() p:SetMoveable(true) end) end
        panel = p
        dock_launcher()
        place_panel()
        ox, oy = panel:Position()

        -- Header rail: logo badge, title, fatigue readout, close button, hairline
        make(panel, 'header_bg', 'card', 4, 4, 360, 34, '', 'rail_bg')
        make(panel, 'logo', 'card', 10, 9, 24, 24, '◆', 'logo')
        make(panel, 'title', 'label', 38, 9, 88, 24, '战斗修改器', 'title', 16)
        fatigue_ui = make(panel, 'fatigue', 'label', 128, 9, 198, 24, fatigue_text, 'hint', 12)
        set_help(fatigue_ui, '完美活力开启时生效：开战后清除部队带入战斗的疲劳。显示“未清”说明游戏拒绝了修改。')
        make(panel, 'close', 'button', 330, 8, 28, 26, '×', 'active', 12)
        make(panel, 'header_div', 'card', 4, 39, 360, 1, '', 'divider')

        collecting = true
        -- Section 1: Supply & Revival
        ui.card_supply = make(panel, 'card_supply', 'card', 8, 45, 352, 86, '', 'active')
        ui.sec_supply = make(panel, 'sec_supply', 'label', 14, 49, 340, 18, '兵力与补给', 'section', 12)
        mode_ui = make(panel, 'mode', 'button', 14, 69, 166, 26, '持续复活：跟随战役', 'accent', 12)
        make(panel, 'revive', 'button', 188, 69, 166, 26, '立即复活并补满生命', 'active', 12)
        make(panel, 'heal', 'button', 14, 99, 166, 26, '治疗存活成员', 'active', 12)
        make(panel, 'ammo', 'button', 188, 99, 166, 26, '补满弹药', 'active', 12)

        -- Section 2: Magic & Suppression
        ui.card_magic = make(panel, 'card_magic', 'card', 8, 136, 352, 86, '', 'active')
        if quick then
            ui.army_refresh = make(panel, 'army_refresh', 'button', 14, 138, 166, 20, '', 'active', 12)
            set_help(ui.army_refresh, quick.standby
                and '本场独立开关。交战后在右侧重复施放本军已拥有的适配技能，计量技能按快充进度施放。保留原版按钮、次数和冷却。'
                or '战前已开启军队技能刷新。这里可暂停额外快充，原版技能的战前冷却、次数及消耗加成持续到战斗结束。')
        else
            ui.sec_magic = make(panel, 'sec_magic', 'label', 14, 140, 166, 18, '法术与防护', 'section', 12)
        end
        ui.shield = make(panel, 'shield', 'button', 188, 138, 166, 20, '', 'active', 12)
        set_help(ui.shield, '仅本场为玩家部队设置友方效果伤害免疫属性，含后加入的玩家部队。弹丸、爆炸和漩涡的覆盖待实测。不会保护 AI 盟军或敌军。')
        magic_ui = make(panel, 'magic', 'button', 14, 160, 166, 26, '', 'active', 12)
        cooldown_ui = make(panel, 'cooldown', 'button', 188, 160, 166, 26, '', 'active', 12)
        silence_ui = make(panel, 'silence', 'button', 14, 190, 166, 26, '', 'active', 12)
        fire_ui = make(panel, 'general_fire', 'button', 188, 190, 166, 26, '', 'active', 12)

        -- Section 3: AI Commander
        ui.card_ai = make(panel, 'card_ai', 'card', 8, 227, 352, 106, '', 'active')
        ui.sec_ai = make(panel, 'sec_ai', 'label', 14, 231, 248, 18, 'AI 将军战术托管', 'section', 12)
        general_ui = make(panel, 'general', 'button', 14, 251, 166, 26, '', 'active', 12)
        doctrine_ui = make(panel, 'doctrine', 'button', 188, 251, 166, 26, '', 'active', 12)
        pick_ui = make(panel, 'general_pick', 'button', 14, 281, 166, 26, '托管 / 收回选中部队', 'active', 12)
        key_ui = make(panel, 'general_key', 'button', 188, 281, 166, 26, '', 'active', 12)
        general_line = make(panel, 'general_line', 'label', 14, 310, 340, 19, '', 'hint', 12, true)

        collecting = false
        buffs.ui(panel, make, normal)

        -- Footer rail: hairline, rail card, status dot, status label
        make(panel, 'footer_div', 'card', 4, 338, 360, 1, '', 'divider')
        make(panel, 'footer_bg', 'card', 4, 339, 360, 29, '', 'rail_bg')
        ui.status_dot = make(panel, 'status_dot', 'card', 14, 349, 8, 8, '', 'ok_dot')
        status_ui = make(panel, 'status', 'label', 28, 342, 328, 22, '', 'muted', 12, true)

        set_help(mode_ui, '点击在 跟随战役 / 开 / 关 之间切换；复活以开战人数为上限，仅手动战斗。')
        set_help(magic_ui, '继承战役设置，可在本场独立切换；开战后每0.1秒补充玩家军队魔法池至至少30、储备至上限（最高100）。关闭后停止补充。')
        set_help(cooldown_ui, '继承战役设置，可在本场独立切换；开战后每0.5秒重置玩家部队主动技能与法术的冷却和使用次数，胜利追击时继续生效。仍需施法动作和有效目标，法术仍消耗魔法。')
        set_help(silence_ui, '继承战役设置，可在本场独立切换；只作用于敌方。每秒禁用敌方单位的法术、主动技能和会触发召唤的被动，召唤出的部队到场即清除。军队技能无法禁用，炮击和增益类军队技能仍可能释放。关闭后恢复敌方技能。')
        set_help(fire_ui, '只影响 AI 选目标，不会关闭友军伤害或改变法术判断。开启后允许向友军附近开火，射线受阻时仍可能换位。关闭后直射兵避开友军，炮兵避开贴近友军的常规目标。仅加射程建议关。默认关闭，手动选择长期保存。')
        set_help(general_ui, '点击在 关 / 全军 / 除主将外 / 仅援军 之间切换。部队仍在你手里：随时可以下令，你下的命令优先，15 秒内 AI 不再插手这支部队。')
        set_help(doctrine_ui, '自动：按敌我强弱决定固守或推进。进攻：立刻列阵推进。固守：只打靠近的敌人。原生 AI：交给游戏自带 AI，部队卡牌变灰。城墙攻防战不论选哪种都交给游戏自带 AI，AI 将军在旁监督：30 秒没动、没杀敌、没开火，或越走离敌人越远的部队，会被临时派去打最近的敌人，接敌或 45 秒后交回。胜利后的追击仍由 AI 将军负责。')
        set_help(pick_ui, '单独交出或收回选中的部队，不受上面的模式限制，和快捷键效果相同。卡牌右上角绿点表示 AI 指挥中，黄点表示你刚接管。')
        set_help(key_ui, '点一下，再按下想用的快捷键。Esc 或再点一次取消。只能用游戏里绑了功能的键，它原来的功能也会触发；想用没被占用的键，先在 选项 → 控制 里把它绑给一个空闲项（如 保存视角 5）。')

        update_supply_section()
        update_magic_buttons()
        update_general_buttons()
        update_hotkey_button()
        sync_status_ui()
        panel:PropagatePriority(210)
        panel:SetVisible(false)
        keep_docking()
    end
    local function load_preferences(pending)
        local loaded, saved_key = pcall(function() return core:svr_load_registry_string(HOTKEY_SETTING) end)
        if loaded and type(saved_key) == 'string' and saved_key ~= '' then hotkey = saved_key end
        local read, saved_fire = pcall(function() return core:svr_load_registry_string(FREE_FIRE_SETTING) end)
        if read and (saved_fire == 'on' or saved_fire == 'off') then free_fire = saved_fire == 'on' end
        guard(function()
            if not pending then return end
            local owner = core:svr_load_string('wh3pt_magic_owner')
            local armies = manager:get_player_alliance():armies()
            for i = 1, armies:count() do
                local army = armies:item(i)
                if army:is_player_controlled() and army:faction_key() == owner then
                    buffs.load()
                    magic_on = core:svr_load_bool('wh3pt_magic_enabled') == true
                    cooldown_on = core:svr_load_bool('wh3pt_cooldown_enabled') == true
                    local native = core:svr_load_bool('wh3pt_quick_enabled') == true
                    local standby = not native and core:svr_load_bool('wh3pt_quick_prepared') == true
                    if (native or standby) and QUICK_DATA and QUICK_DATA.casts then
                        quick = new_quick_charge(manager, QUICK_DATA, owner,
                            native and core:svr_load_bool('wh3pt_quick_fixed') == true, command, report, standby,
                            function(u) return u:is_player_controlled() or general.owns(u) end)
                    end
                    silence_on = core:svr_load_bool('wh3pt_silence_enabled') == true
                    if core:svr_load_bool('wh3pt_general_enabled') == true then general.set_mode('all') end
                    fatigue_on = core:svr_load_bool('wh3pt_vigour_enabled') == true
                    if fatigue_on then show_fatigue('开战后清除疲劳') end
                    local level = tonumber(core:svr_load_string('wh3pt_revive_level'))
                    if level == 0 then campaign_revive_rate = 0
                    elseif level and rate[level] then campaign_revive_rate = rate[level] end
                    vanguard_status = core:svr_load_string('wh3pt_vanguard_status')
                    report('已载入战役设置；复活：' .. (campaign_revive_rate and campaign_revive_rate > 0 and '开' or '关') .. '；本场可独立切换')
                    break
                end
            end
        end)
    end
    local function register_controls()
        core:add_listener('wh3pt_battle_click', 'ComponentLClickUp', function(c)
            if quick and type(c.string)=='string' and c.string:match('^wh3pt_battle_quick_') then return true end
            return (type(c.string) == 'string' and c.string:match('^wh3pt_battle_buff_') ~= nil) or c.string == 'wh3pt_battle_open' or c.string == 'wh3pt_battle_close'
                or c.string == 'wh3pt_battle_mode' or c.string == 'wh3pt_battle_revive'
                or c.string == 'wh3pt_battle_heal' or c.string == 'wh3pt_battle_ammo'
                or c.string == 'wh3pt_battle_magic' or c.string == 'wh3pt_battle_cooldown'
                or c.string == 'wh3pt_battle_shield' or c.string == 'wh3pt_battle_army_refresh'
                or c.string == 'wh3pt_battle_silence' or c.string == 'wh3pt_battle_general'
                or c.string == 'wh3pt_battle_doctrine' or c.string == 'wh3pt_battle_general_pick'
                or c.string == 'wh3pt_battle_general_key' or c.string == 'wh3pt_battle_general_fire'
        end, function(c) guard(function()
            if quick and c.string:match('^wh3pt_battle_quick_') then
                if allowed() and not final_phase then quick.click((c.string:gsub('^wh3pt_battle_quick_', ''))) end
            elseif c.string == 'wh3pt_battle_open' then
                if not drop_launcher() then toggle_panel() end
                start_watching()
            elseif c.string == 'wh3pt_battle_close' then toggle_panel()
            else api.action(string.gsub(c.string, '^wh3pt_battle_', '')) end
        end) end, true)
        core:add_listener('wh3pt_battle_panel_move', 'ComponentMoved', function(c)
            return c.string == 'wh3pt_battle_panel'
        end, function() guard(function()
            if not panel or not panel:Visible(true) then return end
            if (panel.IsDragged and panel:IsDragged()) or panel_drag_x ~= nil or panel_settle > 0 then return end
            local x, y = panel:Position()
            if ui.panel_home_x and math.abs(x - ui.panel_home_x) + math.abs(y - ui.panel_home_y) <= 6 then return end
            local w, h = core:get_ui_root():Dimensions()
            local pw, ph = panel:Dimensions()
            local cx = math.floor(math.max(0, math.min(w - pw, x)))
            local cy = math.floor(math.max(0, math.min(h - ph, y)))
            if cx ~= x or cy ~= y then panel:MoveTo(cx, cy) end
            ui.panel_placed, ui.panel_x, ui.panel_y = true, cx, cy
            ui.panel_home_x, ui.panel_home_y = cx, cy
            core:svr_save_string('wh3pt_battle_panel', cx .. ',' .. cy)
        end) end, true)
        core:add_listener('wh3pt_battle_hotkey', 'ShortcutTriggered', true, function(c)
            guard(function() api.shortcut(c.string) end)
        end, true)
        core:add_listener('wh3pt_battle_mouse_on', 'ComponentMouseOn', function(c)
            return type(c.string) == 'string' and substring(c.string, 1, 13) == 'wh3pt_battle_'
                and substring(c.string, 1, 19) ~= 'wh3pt_battle_quick_'
        end, function(c)
            if c.string == 'wh3pt_battle_open' then hover = true else panel_hover = true end
            guard(start_watching)
        end, true)
        core:add_listener('wh3pt_battle_mouse_off', 'ComponentMouseOff', function(c)
            return c.string == 'wh3pt_battle_open' or c.string == 'wh3pt_battle_panel'
        end, function(c)
            if c.string == 'wh3pt_battle_panel' then panel_hover = false else hover = false end
        end, true)
        core:add_listener('wh3pt_battle_dock_loaded', 'LoadingScreenDismissed', true, function() guard(keep_docking) end, true)
    end
    local function register_battle_callbacks()
        guard(buffs.fast_tick)
        pcall(function()
            if manager:is_siege_battle() then siege_log = new_general_journal('wh3pt_siege.log') end
        end)
        manager:register_phase_change_callback('Deployed', function()
            guard(keep_docking)
            if allowed() then
                siege_snapshot('deployed')
                guard(buffs.fast_tick)
            end
        end)
        manager:real_callback(function()
            if siege_log and allowed() and not cooldown_ready() then siege_snapshot('deployment') end
            guard(api.ui)
        end, 1000, 'wh3pt_battle_ui')
        manager:repeat_callback(function()
            guard(function() api.tick(final_phase) end)
            guard(api.fatigue_tick)
            guard(api.silence_tick)
            if quick and quick.enabled and allowed() and not final_phase and not guard(quick.tick) then
                guard(quick.stop)
                quick=nil
                guard(update_magic_buttons)
            end
            if allowed() then guard(buffs.tick) end
            if shield.on and allowed() then guard(shield.update) end
        end, 1000, 'wh3pt_battle_revival')
        manager:repeat_callback(function()
            guard(api.magic_tick)
        end, 100, 'wh3pt_battle_magic')
        manager:repeat_callback(function()
            if allowed() then guard(buffs.fast_tick) end
        end, 500, 'wh3pt_battle_buffs')
        manager:repeat_callback(function() guard(api.general_tick) end, GENERAL_TUNE.tick, 'wh3pt_battle_general')
        for _, command_name in ipairs({'Move', 'Move Orientation Width', 'Move Rotation Angle', 'Attack Unit',
                'Attack Building', 'Climb/Dock Building', 'Special Ability', 'Halt', 'Withdraw'}) do
            manager:register_command_handler_callback(command_name, function() guard(general.player_order) end,
                'wh3pt_general_' .. command_name)
        end
        manager:register_phase_change_callback('VictoryCountdown', function()
            final_phase = true
            if quick then guard(quick.stop); guard(update_magic_buttons) end
            general.victory()
            guard(function() api.tick(true) end)
        end)
        manager:register_phase_change_callback('Complete', function()
            if quick then guard(quick.stop); quick=nil end
            guard(buffs.stop)
            shield.on = false
            if next(shield.changed) then guard(shield.sync) end
            stopped = true
            capturing = false
            for _, proc in ipairs({'wh3pt_battle_revival', 'wh3pt_battle_magic', 'wh3pt_battle_buffs', 'wh3pt_battle_general',
                                   'wh3pt_battle_ui', 'wh3pt_battle_dock', 'wh3pt_battle_watch',
                                   'wh3pt_battle_capture', 'wh3pt_battle_flash', 'wh3pt_battle_keep_camera',
                                   'wh3pt_battle_readback'}) do
                pcall(function() manager:remove_process(proc) end)
            end
            for _, listener in ipairs({'wh3pt_battle_click', 'wh3pt_battle_panel_drag', 'wh3pt_battle_hotkey',
                                       'wh3pt_battle_mouse_on', 'wh3pt_battle_mouse_off', 'wh3pt_battle_dock_loaded'}) do
                pcall(function() core:remove_listener(listener) end)
            end
            guard(general.stop)
            magic_on, cooldown_on, fatigue_on, silence_on, controllers, magic_caps = false, false, false, false, {}, {}
            update_supply_section()
            update_magic_buttons()
            update_general_buttons()
            if panel then panel:SetVisible(false) end
            if launcher then launcher:SetVisible(false) end
        end)
    end
    function api.start()
        if started then return false end
        local pending = core:svr_load_bool('wh3pt_magic_pending')
        core:svr_save_bool('wh3pt_magic_pending', false)
        if not allowed() then return false end
        started = true
        load_preferences(pending)
        register_controls()
        register_battle_callbacks()
        log('Started: revival timer 1000ms; magic timer 100ms; F9 panel registered')
        return true
    end
    function api.status() return last_status, mode end
    function api.magic_state() return magic_on, cooldown_on end
    function api.fatigue_state() return fatigue_on, fatigue_text end
    function api.silence_state() return silence_on, silence_blocked, silence_removed end
    function api.hotkey() return hotkey, capturing end
    function api.free_fire() return free_fire end
    general = new_general(manager, {data=GENERAL_DATA, log=log,
        report=function(text)
            report(text, string.find(tostring(text), '已停止', 1) and 'danger' or 'ok')
        end,
        journal_file='wh3pt_general.log',
        free_cooldowns=function() return cooldown_on end,
        free_winds=function() return magic_on end,
        free_fire=function() return free_fire end,
        walled=function()
            return manager:is_siege_battle() and not string.find(tostring(manager:battle_type()), 'unfortified')
        end})
    load_mod_catalog('buff',BUFF_DATA)
    buffs = create_battle_buffs(manager, general, BUFF_DATA or {}, fit_text, set_help, report)
    api.general = general
    return api
end

-- Native battle loader loads chunks, but does NOT call core:execute_mods().
-- Start on its completion event; loading-screen dismissal is an idempotent fallback.
local runtime
function wh3pt_battle()
    if runtime then return runtime end
    if not bm or not core then return end
    local ok, err = pcall(function()
        local candidate = new_battle_trainer(bm)
        if candidate.start() then runtime = candidate end
    end)
    if not ok then
        local logger = type(ModLog) == 'function' and ModLog or out
        logger('[WH3PT battle] Startup failed: ' .. tostring(err))
    end
    return runtime
end
if core then
    for _, event in ipairs({'ScriptEventAllModsLoaded', 'LoadingScreenDismissed'}) do
        core:add_listener('wh3pt_battle_boot_' .. event, event, true, wh3pt_battle, true)
    end
end

return {new=new_battle_trainer}
