-- What the campaign panel shows and how clicks move through it. The model
-- (effects, commands, read-back) stays in panel.lua and is reached through ctx;
-- nothing here touches game state directly except saved UI preferences.
local function create_views(ctx)
    local K, M = ctx.kit, ctx.model
    local PREFIX, PAGES, COMMANDS, STRATEGIC = ctx.prefix, ctx.pages, ctx.commands, ctx.strategic
    local definitions, command_defs, draft, cmd_draft, favourites = ctx.definitions, ctx.command_defs, ctx.draft, ctx.cmd_draft, ctx.favourites
    local px, label, card, button, input, refit = K.px, K.label, K.card, K.button, K.input, K.refit
    local substring = string.sub_lua or string.sub
    local literal_find = string.find_lua or string.find
    local CX, CW, ROW_W, RAIL_W, DESIGN_W, FRAME_INSET = K.CX, K.CW, K.ROW_W, K.RAIL_W, K.DESIGN_W, K.FRAME_INSET
    local PAGE_Y, LIST_Y, ROW_H, ROW_GAP, SECTION_H, CHIP_H = 62, 102, 52, 4, 30, 28
    local ELITE_LIST_Y, ELITE_ROW_H, LIST_PAGE_SIZE = 154, 64, 50
    local V = {}
    -- UI state. Model state (busy, selection, native pool) lives in M.
    local ui = {
        group = '总览', query = '', search_text = '', search_open = false, only_favourites = false,
        visible = false, collapsed = false, sheet = false, overlay = nil,
        strategic_sort = 'recruitment_cost', strategic_category = 'all', strategic_page = 1, own_regiments = true,
        anc_rarity = 'all', anc_slot = 'all', anc_sort = 'rarity', anc_page = 1, own_ancillaries = true,
        buff_page = 1, buff_group = '全部',
        home_resource_page = 1, armed = nil, undo = nil,
    }
    V.ui = ui
    local panel, launcher, rows_parent, overlay_parent, title_ui, rail_count_ui, status_ui, status_dot_ui, list_ui, search
    local current_rows, strategic_inputs, strategic_draft = {}, {}, {}
    local gen, timer_seq = 0, 0
    local homes = {}
    local ui_root, create_ui, cached_items, row_states
    local D = {}
    local function root_key(root)
        if not root then return nil end
        return root.Address and tostring(root:Address()) or root
    end
    local skill_editor

    -- Real-time timers for countdowns: campaign time pauses in dialogs.
    local function later(ms, fn)
        timer_seq = timer_seq + 1
        local name = PREFIX .. 'ui_timer_' .. timer_seq
        if cm.real_callback then cm:real_callback(fn, ms, name) else cm:callback(fn, ms / 1000) end
    end
    V.later = later

    local function group_digits(n)
        local s = tostring(math.floor((tonumber(n) or 0) + 0.5))
        local neg = substring(s, 1, 1) == '-'
        if neg then s = substring(s, 2) end
        local tail = ''
        while #s > 3 do
            tail = ',' .. substring(s, #s - 2) .. tail
            s = substring(s, 1, #s - 3)
        end
        return (neg and '-' or '') .. s .. tail
    end

    local function row_detail(def, ok)
        if not ok then return '读取失败，请重新打开面板' end
        if def.charge_by_faction and not def.charge_by_faction[ctx.faction_name()] then
            return '免冷却、次数 +999，特殊机制按原进度快速充能'
        end
        if def.hint and def.hint ~= '' then return def.hint end
        return '范围 ' .. tostring(def.min or 0) .. '～' .. tostring(def.max) .. def.unit
    end

    local function section(parent, id, dy, title, right_text, width)
        width = width or CW
        label(parent, 'sec_' .. id, CX, dy, width - 130, 24, title, 'section')
        if right_text then label(parent, 'secr_' .. id, CX + width - 130, dy, 130, 24, right_text, 'quiet_right') end
        card(parent, 'div_' .. id, CX, dy + 25, width, 1, '', 'divider')
    end

    local function active_row(parent, prefix, it, x, w, ry)
        local id = it.def.id
        local split = math.floor(w * 0.5)
        card(parent, prefix .. '_row_' .. id, x, ry, w, 32, '', 'active')
        label(parent, prefix .. '_name_' .. id, x + 12, ry + 4, split - 12, 24, it.def.label, 'body')
        label(parent, prefix .. '_val_' .. id, x + split, ry + 4, w - split - 48, 24, it.text,
            it.pending and 'quiet_right' or 'accent_right')
        button(parent, 'off_' .. id, x + w - 34, ry + 3, 30, 26, '×', 'ghost_card')
    end

    local function selected_name()
        local ok, name = pcall(function()
            local ch = cm:get_character_by_cqi(M.selected_cqi)
            local surname = ch:get_surname()
            return common.get_localised_string(ch:get_forename())
                .. (surname ~= '' and (' ' .. common.get_localised_string(surname)) or '')
        end)
        return ok and name ~= '' and name or ('#' .. tostring(M.selected_cqi))
    end

    -- Search bar: typing has no engine event, so a button runs the query.
    local function draw_search(parent, with_favourites)
        local extra = with_favourites and 36 or 0
        local sw = CW - 56 - 6 - 32 - 6 - extra
        search = input(parent, 'search', CX, 60, sw, 32, ui.search_text)
        button(parent, 'search_go', CX + sw + 6, 60, 56, 32, '搜索', 'accent')
        if with_favourites then
            button(parent, 'favourites_only', CX + CW - 32 - extra, 62, 30, 28, ui.only_favourites and '★' or '☆',
                ui.only_favourites and 'chip_on' or 'chip')
        end
        button(parent, 'search_clear', CX + CW - 32, 60, 32, 32, '×', 'active')
    end

    -- One strip of context above a list page: what the page acts on right now,
    -- with the favourites filter and search on its right.
    function D.strip(parent)
        if ui.search_open then return draw_search(parent, true) end
        local main, sub, lit = '', '', false
        local ok_f, f = pcall(ctx.faction)
        if ui.only_favourites then
            main, sub = '只看收藏', '点 ☆ 取消筛选；收藏的功能也显示在总览的常用区'
        elseif ui.group == '军队' then
            local count = tostring(#(ok_f and ctx.collect_characters(f, false) or {}))
            lit = M.selected_cqi ~= nil
            main = (lit and ('已选中 ' .. selected_name()) or '未选中角色') .. ' · 在役将领 ' .. count .. ' 名'
            local targets = ctx.targets()
            sub = targets and targets.summary() or '请先选中我方军队'
        elseif ui.group == '内政' then
            main = '国库 ' .. ((ok_f and f.treasury) and (group_digits(f:treasury()) .. ' 金') or '—')
            local ops = ctx.ops and ctx.ops()
            local sel = ops and ops.summary and ops.summary() or nil
            if sel then
                lit = true
                main = main .. ' · ' .. sel
            end
            local ok_i, income = pcall(function() return f:income() end)
            sub = ok_i and type(income) == 'number' and ('预计每回合收入 ' .. group_digits(income) .. ' 金') or '预计收入以顶栏为准'
        else
            main, sub = '全部只在手动战斗生效', '战役地图上只保存设置；不影响战前预测和自动结算'
        end
        card(parent, 'strip', CX, 60, CW, 38, '', lit and 'accent' or 'active')
        local spawn = ui.group=='军队' and not ui.only_favourites
        local width = CW - 28 - 92 - (spawn and 82 or 0)
        label(parent, 'strip_main', CX + 14, 62, width, 18, main, lit and 'accent' or 'muted')
        label(parent, 'strip_sub', CX + 14, 80, width, 16, sub, 'hint')
        if spawn then button(parent,'spawn_open',CX+CW-170,65,76,28,'生成角色','accent') end
        button(parent, 'favourites_only', CX + CW - 88, 65, 30, 28, ui.only_favourites and '★' or '☆',
            ui.only_favourites and 'chip_on' or 'chip')
        button(parent, 'search_open', CX + CW - 52, 65, 44, 28, '搜索', 'chip')
    end

    -- ------------------------------------------------------------------
    -- Native scroll list. ui/wh3pt/list is the engine's Listview: it clips,
    -- scrolls and owns the wheel; the panel only fills it. The key names what
    -- the list shows, not its rows: the list survives renders while the key is
    -- unchanged, which keeps the scroll position. Within it a row is rebuilt
    -- only when its signature changes, moves when rows above it change height,
    -- and goes when a render no longer draws it.
    -- ------------------------------------------------------------------
    local function prune_controls()
        local keep = ui.panel_controls
        if not keep then return end
        for k in pairs(ctx.controls) do
            if not keep[k] then ctx.controls[k] = nil end
        end
    end

    local function close_list()
        if list_ui then list_ui.view:Destroy(); list_ui = nil; prune_controls() end
    end

    local function child_of(parent, name)
        local found = parent:Find(name, false)
        return found and UIComponent(found) or nil
    end

    local function fit_part(u, w, h)
        u:SetCanResizeWidth(true); u:SetCanResizeHeight(true); u:Resize(w, h)
    end

    local function open_list(key, content_h, top, bottom, step)
        top, bottom = top or LIST_Y, bottom or K.CONTENT_BOTTOM
        content_h = math.max(1, content_h)
        local x0, y0 = px(CX), px(top)
        local row_w = px(CX + ROW_W) - x0
        if list_ui and list_ui.key == key and list_ui.bottom == bottom then
            if list_ui.content_h ~= content_h then
                fit_part(list_ui.box, row_w, px(content_h))
                list_ui.content:Resize(row_w, px(content_h))
                if list_ui.box.Layout then pcall(function() list_ui.box:Layout() end) end
                list_ui.content_h = content_h
            end
            return
        end
        close_list()
        local ox, oy = K.origin()
        local w, h = px(CX + CW) - x0, px(bottom) - y0
        local view = K.make(panel, 'list', 'ui/wh3pt/list', nil, ox + x0, oy + y0, w, h)
        local clip = assert(child_of(view, 'list_clip'), '缺少列表裁剪区')
        local box = assert(child_of(clip, 'list_box'), '缺少列表容器')
        fit_part(clip, row_w, h)
        fit_part(box, row_w, px(content_h))
        local slider = child_of(view, 'vslider')
        if slider then
            local arrow = child_of(slider, 'top')
            local _, arrow_h = (arrow or slider):Dimensions()
            local slider_w = slider:Dimensions()
            fit_part(slider, slider_w, h - 2 * (arrow and arrow_h or px(24)))
            pcall(function() slider:SetProperty('step_size', tostring(px(step or ROW_H + ROW_GAP))) end)
        end
        local content = K.make(box, 'list_content', 'ui/wh3pt/label', nil, ox + x0, oy + y0, row_w, px(content_h), '', 'active')
        if box.Layout then pcall(function() box:Layout() end) end
        view:PropagatePriority(200)
        list_ui = {key = key, view = view, box = box, content = content, content_h = content_h, top = top, bottom = bottom, rows = {}}
    end

    -- Places one list row at design position y: an unchanged row only moves there.
    local function list_row(id, y, h, signature, draw)
        local entry = list_ui.rows[id]
        if not entry or entry.signature ~= signature then
            if entry then entry.holder:Destroy() end
            local holder = label(list_ui.content, 'row_' .. id, CX, y, ROW_W, h, '')
            entry = {signature = signature, holder = holder, y = y, row = draw(holder)}
            list_ui.rows[id] = entry
        elseif entry.y ~= y then
            local ox, oy = K.origin()
            entry.holder:MoveTo(ox + px(CX), oy + px(y))
            entry.y = y
        end
        list_ui.drawn[id] = true
        return entry.row
    end

    -- Runs fn with the design origin moved so that the list's top maps to the
    -- top of the scrolled content; rows then use the same coordinates as everything
    -- else. Rows fn did not draw have left the list.
    local function in_list(fn)
        local cx, cy = list_ui.content:Position()
        local saved_x, saved_y = K.origin()
        K.set_origin(cx - px(CX), cy - px(list_ui.top))
        list_ui.drawn = {}
        local ok, err = pcall(fn)
        K.set_origin(saved_x, saved_y)
        if not ok then error(err, 0) end
        for id, entry in pairs(list_ui.rows) do
            if not list_ui.drawn[id] then
                entry.holder:Destroy()
                list_ui.rows[id] = nil
            end
        end
    end

    -- The character picker shares the army tab, search and native scroll list.
    function D.characters()
        local parent,s,api=rows_parent,ui.spawn,ctx.spawn()
        draw_search(parent)
        button(parent,'spawn_back',CX,98,54,26,'返回','chip')
        for i,key in ipairs({'本体','Mod','领主','英雄'}) do
            local active=(i<=2 and s.source==key) or (i>2 and s.kind==key)
            button(parent,'spawn_filter_'..i,CX+58+(i-1)*56,98,52,26,key,active and 'chip_on' or 'chip')
        end
        button(parent,'spawn_scan',CX+CW-108,98,108,26,api.scanning and '扫描中…' or '重扫 Mod','chip')
            :SetDisabled(api.scanning or api.pending~=nil)
        local mods=s.source=='Mod'
        local match,query={},ui.query:lower()
        for _,r in ipairs(mods and (api.mods or {}) or api.stock) do
            if (s.kind=='领主')==(r.agent=='general') and (query=='' or
                literal_find((r.label..' '..r.id..' '..(r.mod or '')):lower(),query,1,true)) then
                match[#match+1]=r
            end
        end
        local place=M.selected_cqi and selected_name() or '首都'
        local note=mods and api.warning and ' · 扫描不完整' or ''
        label(parent,'spawn_location',CX,128,CW,24,#match..' 项 · 在'..place..'附近生成'..note,'muted')
        s.shown={}
        if #match==0 then
            close_list()
            label(parent,'spawn_empty',CX,184,CW,32,mods and api.scanning and '正在读取启用的 Mod…'
                or '无匹配角色，请更换筛选或检查已启用的 Mod','quiet_center')
            return
        end
        local pages=math.ceil(#match/LIST_PAGE_SIZE)
        s.page=math.max(1,math.min(pages,s.page))
        local start=(s.page-1)*LIST_PAGE_SIZE
        local count=math.min(#match-start,LIST_PAGE_SIZE)
        local bottom=K.CONTENT_BOTTOM-(pages>1 and 34 or 0)
        open_list('spawn:'..s.source..s.kind..s.page..query,count*54-4,154,bottom,54)
        in_list(function()
            for i=1,count do
                local r,y=match[start+i],154+(i-1)*54
                s.shown[r.id]=r
                local armed=s.confirm==r and s.anchor==M.selected_cqi
                local disabled=M.busy or api.pending~=nil or (mods and api.scanning)
                local sig=table.concat({r.id,r.label,tostring(armed),tostring(disabled),r.mod or ''},'|')
                list_row('spawn_'..i,y,50,sig,function(holder)
                    card(holder,'spawn_card_'..i,CX,y,ROW_W,50,'',armed and 'enabled' or 'active')
                    local title=label(holder,'spawn_title_'..i,CX+10,y+2,ROW_W-110,23,r.label,'body')
                    local hint=(r.special and '特殊 · ' or '')..(r.mod or r.id)
                    label(holder,'spawn_detail_'..i,CX+10,y+25,ROW_W-110,20,hint,'hint')
                    K.tooltip(title,r.label..'\n'..r.id..'\n'..(r.mod or '本体')..' · '..r.agent)
                    local b=button(holder,'spawn_make_'..r.id,CX+ROW_W-94,y+10,86,30,
                        armed and '确认生成' or '生成',armed and 'accent' or 'chip')
                    b:SetDisabled(disabled)
                    K.tooltip(b,'请先备份存档。跨派系角色可能缺少专属机制。特殊角色已有同类时不可生成。')
                end)
            end
        end)
        if pages>1 then
            local y=K.CONTENT_BOTTOM-30
            button(parent,'spawn_prev',CX,y,64,26,'上页','chip'):SetDisabled(s.page==1)
            label(parent,'spawn_page',CX+68,y,CW-136,26,s.page..' / '..pages,'quiet_center')
            button(parent,'spawn_next',CX+CW-64,y,64,26,'下页','chip'):SetDisabled(s.page==pages)
        end
    end

    -- Rows. The state button only shows and flips the state; a changed value
    -- on a live row grows the row by a line with its own 应用 / 还原 chips.
    local function draft_matches(raw, actual)
        local n = tonumber(raw)
        return n ~= nil and actual ~= nil and math.abs(n - actual) <= 0.001
    end
    local function row_state(def)
        local state = row_states and row_states[def.id]
        local ok, active, actual
        if state then ok, active, actual = state[1], state[2], state[3]
        else
            ok, active, actual = pcall(ctx.read, def)
            if row_states then row_states[def.id] = {ok, active, actual} end
        end
        local lit = ok and active
        local changed = lit and not def.toggle and not draft_matches(draft[def.id], actual)
        return ok, lit, actual, changed
    end

    local function row_height(def, changed)
        return ROW_H + (def.presets and 32 or 0) + (changed and CHIP_H or 0)
    end

    local function row_head(parent, def, ry, width, lit, detail)
        local starred = favourites[def.id]
        button(parent, 'fav_' .. def.id, CX + 6, ry + 13, 26, 26, starred and '★' or '☆',
            starred and (lit and 'star_lit' or 'star') or (lit and 'ghost_lit' or 'ghost_card'))
        label(parent, 'name_' .. def.id, CX + 36, ry + 4, width, 24, def.short or def.label, lit and 'accent' or 'active')
        label(parent, 'info_' .. def.id, CX + 36, ry + 27, width, 20, detail, 'hint')
    end

    local function draw_row(parent, def, ry)
        local ok, lit, actual, changed = row_state(def)
        local row = {def = def}
        local height = row_height(def, changed)
        card(parent, 'card_' .. def.id, CX, ry, ROW_W, height, '', lit and 'enabled' or 'active')
        local right = CX + ROW_W - 8
        button(parent, 'toggle_' .. def.id, right - 56, ry + 13, 56, 26,
            not ok and '异常' or lit and '● 开' or '○ 关',
            not ok and 'inactive' or lit and 'enabled' or 'active'):SetDisabled(not ok or M.busy)
        if def.toggle then
            row_head(parent, def, ry, ROW_W - 36 - 72, lit, row_detail(def, ok))
            return row
        end
        row_head(parent, def, ry, ROW_W - 36 - 198, lit, row_detail(def, ok))
        button(parent, 'minus_' .. def.id, right - 182, ry + 13, 26, 26, '−', 'active')
        if def.choices then
            local idx = tonumber(draft[def.id]) or def.default
            button(parent, 'choice_' .. def.id, right - 154, ry + 13, 64, 26, tostring(def.choices[idx] or '?') .. def.unit, 'selected')
        else
            row.input = input(parent, 'input_' .. def.id, right - 154, ry + 13, 64, 26, draft[def.id])
        end
        button(parent, 'plus_' .. def.id, right - 88, ry + 13, 26, 26, '+', 'active')
        local line = ry + ROW_H - 2
        if def.presets then
            local count = #def.presets
            local pw = (ROW_W - 36 - 8 - 6 * (count - 1)) / count
            for i, v in ipairs(def.presets) do
                local btn_id = def.id == 'income' and ('incomequick_' .. tostring(v)) or ('presetval_' .. tostring(i) .. '_' .. def.id)
                local btn_txt = (def.preset_labels and def.preset_labels[i]) or ('+' .. tostring(v) .. def.unit)
                button(parent, btn_id, CX + 36 + (i - 1) * (pw + 6), line,
                    pw, 26, btn_txt, 'active'):SetDisabled(not ok or M.busy)
            end
            line = line + 32
        end
        if changed then
            local shown = def.choices and tostring(def.choices[actual] or actual) or tostring(actual)
            label(parent, 'pending_' .. def.id, CX + 36, line, ROW_W - 36 - 160, 24,
                '当前 ' .. shown .. def.unit .. ' · 未应用', 'hint')
            local target = def.choices and tostring(def.choices[tonumber(draft[def.id])] or '?') or tostring(draft[def.id])
            button(parent, 'apply_' .. def.id, right - 148, line, 90, 24, '应用 ' .. target .. def.unit, 'accent'):SetDisabled(M.busy)
            button(parent, 'revert_' .. def.id, right - 54, line, 54, 24, '还原', 'ghost_lit')
        end
        return row
    end

    local function draw_command_row(parent, cmd, ry)
        local row = {def = cmd, is_cmd = true}
        local right = CX + ROW_W - 8
        local text, disabled, state = cmd.btn, M.busy, 'accent'
        local lit, changed, reserve_val = false, false, 0
        local mortarchs = ctx.mortarchs()
        if cmd.id == 'full_map' then
            lit = M.full_map and not M.full_map_pending
            text = M.full_map_pending and '重试' or (lit and '● 开' or '○ 关')
            state = lit and 'enabled' or 'active'
        elseif cmd.id == 'mortarchs' then
            local on = mortarchs and mortarchs.enabled() == true
            lit = on
            text, state = on and '● 开' or '○ 关', on and 'enabled' or 'active'
            disabled = M.busy or not (mortarchs and mortarchs.supported())
        elseif cmd.id == 'mortarch_buildings' then
            disabled = M.busy or not (mortarchs and mortarchs.buildings_supported())
        elseif cmd.id == 'auto_upgrade' then
            local upgrades = ctx.auto_upgrade()
            local on = upgrades and upgrades.enabled() == true
            reserve_val = upgrades and upgrades.reserve() or 0
            lit = on
            changed = on and tonumber(cmd_draft.auto_upgrade) ~= reserve_val
            text, state = on and '● 开' or '○ 关', on and 'enabled' or 'active'
        elseif cmd.id == 'points_per_rank' then
            lit = ctx.auto_skills().per_rank() > 1
        elseif cmd.id == 'auto_skills' then
            local skills = ctx.auto_skills()
            local on = skills and skills.enabled() == true
            lit = on
            text, state = on and '● 开' or '○ 关', on and 'enabled' or 'active'
            if skills and not skills.available() then text, disabled = '缺技能表', true end
        elseif cmd.id == 'teleport' then
            local tp = ctx.teleport and ctx.teleport()
            local on = tp and tp.enabled() == true
            lit = on
            text, state = on and '● 待选' or '○ 关', on and 'enabled' or 'active'
        end
        local h = ROW_H + (changed and CHIP_H or 0)
        card(parent, 'card_cmd_' .. cmd.id, CX, ry, ROW_W, h, '', lit and 'enabled' or 'active')
        button(parent, 'cmd_' .. cmd.id, right - 56, ry + 13, 56, 26, text, state):SetDisabled(disabled)
        if cmd.toggle then
            local width = ROW_W - 36 - 72
            if cmd.id == 'auto_skills' then
                button(parent, 'skill_template', right - 124, ry + 13, 64, 26, '模板', 'active'):SetDisabled(disabled)
                width = width - 68
            end
            row_head(parent, cmd, ry, width, lit, cmd.hint)
            return row
        end
        row_head(parent, cmd, ry, ROW_W - 36 - 198, lit, cmd.hint)
        button(parent, 'cminus_' .. cmd.id, right - 182, ry + 13, 26, 26, '−', 'active')
        row.input = input(parent, 'cinput_' .. cmd.id, right - 154, ry + 13, 64, 26, cmd_draft[cmd.id])
        button(parent, 'cplus_' .. cmd.id, right - 88, ry + 13, 26, 26, '+', 'active')
        if changed then
            local line = ry + ROW_H - 2
            label(parent, 'cpending_' .. cmd.id, CX + 36, line, ROW_W - 36 - 160, 24,
                '留存 ' .. tostring(reserve_val) .. '金 · 未应用', 'hint')
            button(parent, 'capply_' .. cmd.id, right - 148, line, 90, 24,
                '应用 ' .. tostring(cmd_draft[cmd.id]) .. '金', 'accent'):SetDisabled(M.busy)
            button(parent, 'crevert_' .. cmd.id, right - 54, line, 54, 24, '还原', 'ghost_lit')
        end
        return row
    end

    local function draw_empty_state(parent, title, subtitle, action_id, action_label)
        local ey = LIST_Y + 16
        card(parent, 'empty_card', CX, ey, CW, 168, '', 'active')
        label(parent, 'empty_t1', CX + 16, ey + 30, CW - 32, 30, title, 'title_center')
        label(parent, 'empty_t2', CX + 16, ey + 66, CW - 32, 22, subtitle, 'quiet_center')
        if action_id then
            button(parent, action_id, CX + (CW - 148) / 2, ey + 108, 148, 34, action_label, 'accent')
        end
    end

    local function command_signature(def)
        local mortarchs, upgrades, skills = ctx.mortarchs(), ctx.auto_upgrade(), ctx.auto_skills()
        local tp = ctx.teleport and ctx.teleport()
        return table.concat({tostring(cmd_draft[def.id]), tostring(favourites[def.id]), tostring(M.busy),
            tostring(def.id == 'mortarchs' and mortarchs and mortarchs.enabled()),
            tostring(def.id == 'full_map' and M.full_map),
            tostring(def.id == 'full_map' and M.full_map_pending),
            tostring(def.id == 'auto_upgrade' and upgrades and upgrades.enabled()),
            tostring(def.id == 'auto_upgrade' and upgrades and upgrades.reserve()),
            tostring(def.id == 'points_per_rank' and skills and skills.per_rank()),
            tostring(def.id == 'auto_skills' and skills and skills.enabled()),
            tostring(def.id == 'teleport' and tp and tp.enabled())}, '|')
    end

    local function feature_signature(def)
        local ok, lit, actual, changed = row_state(def)
        return table.concat({tostring(ok), tostring(lit), tostring(actual), tostring(changed),
            tostring(favourites[def.id]), tostring(draft[def.id]), tostring(M.busy)}, '|'), changed
    end

    local function mortarch_hidden(def)
        local mortarchs = ctx.mortarchs()
        return (def.id == 'mortarchs' or def.id == 'mortarch_buildings') and not (mortarchs and mortarchs.supported())
    end

    -- Appends one feature or command row entry; returns the height it takes.
    local function entry_for(def)
        if command_defs[def.id] then
            local upgrades = def.id == 'auto_upgrade' and ctx.auto_upgrade() or nil
            local changed = upgrades and upgrades.enabled() and tonumber(cmd_draft.auto_upgrade) ~= upgrades.reserve()
            return {def = def, h = ROW_H + (changed and CHIP_H or 0), signature = command_signature(def), draw = draw_command_row}
        end
        local signature, changed = feature_signature(def)
        return {def = def, h = row_height(def, changed), signature = signature, draw = draw_row}
    end

    local function matches(def)
        if ui.only_favourites and not favourites[def.id] then return false end
        if ui.query == '' then return true end
        return literal_find(def.short or def.label, ui.query, 1, true)
            or literal_find(def.label, ui.query, 1, true)
            or literal_find(def.id, ui.query, 1, true)
            or (def.hint ~= nil and def.hint ~= '' and literal_find(def.hint, ui.query, 1, true) ~= nil)
    end

    -- ------------------------------------------------------------------
    -- Catalog pages: sections of the current page, or every page when the
    -- favourites filter or a search is on.
    -- ------------------------------------------------------------------
    function D.catalog()
        local entries, total = {}, 0
        local cross = ui.query ~= '' or ui.only_favourites
        for _, page in ipairs(PAGES) do
            for index, block in ipairs((cross or ui.group == page.name) and page.sections or {}) do
                local title = {title = (cross and (page.name .. ' · ') or '') .. block[1], id = page.name .. index}
                for i = 2, #block do
                    local def = definitions[block[i]] or command_defs[block[i]]
                    if not mortarch_hidden(def) and matches(def) then
                        if title then
                            entries[#entries + 1] = title
                            total = total + SECTION_H
                            title = nil
                        end
                        local entry = entry_for(def)
                        entries[#entries + 1] = entry
                        total = total + entry.h + ROW_GAP
                    end
                end
            end
        end
        if #entries == 0 then
            close_list()
            if ui.only_favourites and ui.query == '' then
                draw_empty_state(rows_parent, '收藏夹还是空的', '在列表中点 ☆ 即可收藏常用功能', 'clear_filter', '清除筛选')
            else
                draw_empty_state(rows_parent, '未找到 “' .. (ui.query ~= '' and ui.query or '条件') .. '”',
                    '换个关键词，或清除搜索', 'empty_clear', '清除搜索')
            end
            return
        end
        open_list(table.concat({'catalog', ui.group, ui.query, tostring(ui.only_favourites)}, '|'), total - ROW_GAP)
        in_list(function()
            local y = LIST_Y
            for _, entry in ipairs(entries) do
                if entry.title then
                    local top = y
                    list_row('section_' .. entry.id, y, SECTION_H, entry.title, function(holder)
                        label(holder, 'sec_' .. entry.id, CX, top + 4, ROW_W, 20, entry.title, 'section')
                        card(holder, 'div_' .. entry.id, CX, top + 25, ROW_W, 1, '', 'divider')
                    end)
                    y = y + SECTION_H
                else
                    local top, def, draw = y, entry.def, entry.draw
                    current_rows[#current_rows + 1] = list_row(def.id, y, entry.h, entry.signature, function(holder)
                        return draw(holder, def, top)
                    end)
                    y = y + entry.h + ROW_GAP
                end
            end
        end)
    end

    -- ------------------------------------------------------------------
    -- Overview: treasury, special resource, favourites, one-click actions and
    -- what is in effect, as one scrolling list.
    -- ------------------------------------------------------------------
    local function favourite_defs()
        local result = {}
        for _, page in ipairs(PAGES) do
            for _, block in ipairs(page.sections or {}) do
                for i = 2, #block do
                    local def = definitions[block[i]] or command_defs[block[i]]
                    if favourites[def.id] and not mortarch_hidden(def) then result[#result + 1] = def end
                end
            end
        end
        return result
    end

    local function draw_gold_block(holder, y, income_text, income_on)
        section(holder, 'gold', y, '国库资金', nil, ROW_W)
        local ok_f, f = pcall(ctx.faction)
        local gold = (ok_f and f.treasury) and (group_digits(f:treasury()) .. ' 金') or '—'
        label(holder, 'gold_val', CX, y + 30, ROW_W - 3 * 64 - 3 * 8, 36, gold, 'value')
        for idx, item in ipairs({{10000, '+1万'}, {50000, '+5万'}, {200000, '+20万'}}) do
            local b = button(holder, 'gold_' .. tostring(item[1]), CX + ROW_W - (4 - idx) * 64 - (3 - idx) * 8, y + 30, 64, 36, item[2], 'active')
            b:SetDisabled(M.busy)
        end
        button(holder, 'income_open', CX + ROW_W - 180, y, 180, 24,
            '收入增幅  ' .. income_text .. '  ›',
            income_on and 'enabled' or 'ghost_page')
    end

    local function draw_resource_block(holder, y, resources)
        local item = resources[ui.home_resource_page]
        local key = 'resource_' .. item.index
        card(holder, 'home_resource_card', CX, y, ROW_W, 64, '', 'active')
        local icon = K.icon(holder, 'home_resource_icon', CX + 8, y + 16, 32, 32)
        if item.def.icon and item.def.icon ~= '' then icon:SetImagePath(item.def.icon, 0, false) end
        icon:SetTooltipText(ctx.strategic_name(item.def) .. '：当前 ' .. item.value ..
            (item.def.kind == 'sigils' and '\n设置剩余可用数量；保留已强化的符印' or ''), true)
        label(holder, 'home_resource_name', CX + 48, y + 2, ROW_W - 140, 24, ctx.strategic_name(item.def), 'body')
        local initial = strategic_draft[key] or tostring(item.value)
        local value = input(holder, 'home_resource_value', CX + 48, y + 30, 88, 26, initial)
        label(holder, 'home_resource_current', CX + 142, y + 30, ROW_W - 220, 26, '当前 ' .. item.value, 'quiet')
        button(holder, 'resource_do_' .. item.index, CX + ROW_W - 68, y + 30, 60, 26, '设置', 'accent'):SetDisabled(M.busy)
        if #resources > 1 then
            button(holder, 'resource_prev', CX + ROW_W - 90, y + 2, 24, 24, '‹', 'active')
            label(holder, 'home_resource_pages', CX + ROW_W - 64, y + 2, 38, 24,
                ui.home_resource_page .. '/' .. #resources, 'center')
            button(holder, 'resource_next', CX + ROW_W - 24, y + 2, 24, 24, '›', 'active')
        end
        return {resource_key = key, input = {widget = value, initial = initial}}
    end

    local function draw_quick_block(holder, y)
        local bw = (ROW_W - 2 * 8) / 3
        for idx, item in ipairs({{'move_all', '补满全部军队'}, {'preset_campaign', #ctx.presets.campaign .. ' 项 · 先预览'},
            {'preset_battle', #ctx.presets.battle .. ' 项 · 先预览'}}) do
            local id, bx = item[1], CX + (idx - 1) * (bw + 8)
            button(holder, 'cmd_' .. id, bx, y, bw, 54, '', 'active'):SetDisabled(M.busy)
            label(holder, 'ptitle_' .. id, bx + 4, y + 6, bw - 8, 24, command_defs[id].short, 'center')
            label(holder, 'psub_' .. id, bx + 4, y + 29, bw - 8, 20, item[2], 'quiet_center')
        end
    end

    function D.home(act_list)
        local resources = ctx.faction_actions().resources(false)
        if #resources > 0 then ui.home_resource_page = math.max(1, math.min(ui.home_resource_page, #resources)) end
        local favs = favourite_defs()
        local shown = math.min(#act_list, 6)
        local blocks = {}
        local function block(id, h, signature, draw) blocks[#blocks + 1] = {id = id, h = h, signature = signature, draw = draw} end
        local ok_f, f = pcall(ctx.faction)
        local treasury = ok_f and f.treasury and f:treasury() or 0
        local ok_income, income_on, income_value = pcall(ctx.income.read)
        local income_text = not ok_income and '待核实' or income_on and ('+' .. tostring(income_value) .. '%') or '未开启'
        block('home_gold', 78, table.concat({tostring(treasury), income_text, tostring(M.busy)}, '|'),
            function(holder, y) return draw_gold_block(holder, y, income_text, ok_income and income_on) end)
        if #resources > 0 then
            local item = resources[ui.home_resource_page]
            block('home_res', 72, table.concat({tostring(ui.home_resource_page), tostring(#resources), tostring(item.value),
                tostring(strategic_draft['resource_' .. item.index]), tostring(M.busy)}, '|'),
                function(holder, y) return draw_resource_block(holder, y, resources) end)
        end
        block('home_profile', 46, tostring(M.busy), function(holder, y)
            label(holder, 'profile_title', CX, y, ROW_W - 224, 34, '跨存档配置', 'body')
            local save = button(holder, 'profile_save', CX + ROW_W - 216, y, 104, 34, '保存配置', 'active')
            local load = button(holder, 'profile_load', CX + ROW_W - 104, y, 104, 34, '一键加载', 'accent')
            save:SetTooltipText('覆盖本机配置，保存持续开关、配套数值和精英招募选择。', true)
            load:SetTooltipText('按保存的配置替换当前设置，可撤销。不会执行加钱、加经验或设置资源等指令。', true)
            save:SetDisabled(M.busy)
            load:SetDisabled(M.busy)
        end)
        block('sec_fav', SECTION_H, '常用|' .. #favs, function(holder, y) section(holder, 'fav', y, '常用', #favs > 0 and (#favs .. ' 项') or '点 ☆ 收藏', ROW_W) end)
        if #favs == 0 then
            block('home_fav_empty', 52, 'empty', function(holder, y)
                card(holder, 'fav_empty_card', CX, y, ROW_W, 44, '', 'active')
                label(holder, 'fav_empty_t', CX + 14, y + 10, ROW_W - 28, 24, '在任意列表里点 ☆，常用功能就会出现在这里', 'quiet')
            end)
        end
        for _, def in ipairs(favs) do
            local entry = entry_for(def)
            local draw = entry.draw
            block(def.id, entry.h + ROW_GAP, entry.signature, function(holder, y) return draw(holder, def, y) end)
        end
        block('sec_quick', SECTION_H, 'quick', function(holder, y) section(holder, 'quick', y, '一键操作', nil, ROW_W) end)
        block('home_quick', 66, 'quick|' .. tostring(M.busy), draw_quick_block)
        block('sec_active', SECTION_H, 'active|' .. #act_list .. '|' .. tostring(M.full_map_pending), function(holder, y)
            section(holder, 'active', y, M.full_map_pending and '生效与待重试' or '正在生效',
                M.full_map_pending and ((#act_list-1) .. ' 项生效') or (#act_list .. ' 项'), ROW_W)
        end)
        if #act_list == 0 then
            block('home_empty', 70, 'empty', function(holder, y)
                card(holder, 'empty_active', CX, y, ROW_W, 64, '', 'active')
                label(holder, 'empty_t1', CX + 12, y + 6, ROW_W - 24, 24, '暂无生效的修改', 'center')
                label(holder, 'empty_t2', CX + 12, y + 32, ROW_W - 24, 22, '开启任意功能后会列在这里', 'quiet_center')
            end)
        end
        for i = 1, shown do
            local it = act_list[i]
            block('act_' .. it.def.id, 38, it.text .. '|' .. tostring(M.busy), function(holder, y) active_row(holder, 'act', it, CX, ROW_W, y) end)
        end
        if #act_list > shown then
            block('home_more', 40, tostring(#act_list), function(holder, y)
                button(holder, 'sheet_open', CX, y, ROW_W, 32, '查看全部 ' .. tostring(#act_list) .. ' 项  ›', 'ghost_page')
            end)
        end
        local total = 0
        for _, b in ipairs(blocks) do total = total + b.h end
        open_list('home', total, PAGE_Y)
        in_list(function()
            local y = PAGE_Y
            for _, b in ipairs(blocks) do
                local top, draw = y, b.draw
                -- Rows survive renders, so their inputs are registered every time.
                local row = list_row(b.id, y, b.h, b.signature, function(holder) return draw(holder, top) end)
                if row then
                    if row.def and row.input then current_rows[#current_rows + 1] = row end
                    if row.resource_key then strategic_inputs[row.resource_key] = row.input end
                end
                y = y + b.h
            end
        end)
    end

    -- ------------------------------------------------------------------
    -- Sheet: everything in effect, from any page, with the two-step clear.
    -- ------------------------------------------------------------------
    function D.active_sheet(act_list)
        button(rows_parent, 'sheet_close', CX, 62, 72, 28, '‹ 返回', 'chip')
        label(rows_parent, 'sheet_count', CX + 80, 62, CW - 80, 28, '共 ' .. tostring(#act_list) .. ' 项', 'quiet_right')
        local bottom = K.CONTENT_BOTTOM - 44
        if ui.armed then
            button(rows_parent, 'clear', CX, bottom + 8, CW, 32, '确认全关 · ' .. tostring(ui.armed.left), 'danger_solid'):SetDisabled(M.busy)
        else
            button(rows_parent, 'clear', CX, bottom + 8, CW, 32, '全部关闭…', 'danger'):SetDisabled(M.busy or #act_list == 0)
        end
        if #act_list == 0 then
            close_list()
            label(rows_parent, 'sheet_empty', CX + 16, LIST_Y + 60, CW - 32, 24, '当前没有生效的修改', 'quiet_center')
            return
        end
        open_list('sheet', #act_list * 38 - 6, LIST_Y, bottom)
        in_list(function()
            for i, it in ipairs(act_list) do
                local y = LIST_Y + (i - 1) * 38
                list_row('sheet_' .. it.def.id, y, 32, it.text .. '|' .. tostring(M.busy), function(holder)
                    active_row(holder, 'sheet', it, CX, ROW_W, y)
                end)
            end
        end)
    end

    -- ------------------------------------------------------------------
    -- Elite recruitment: filters stay put, the cards scroll.
    -- ------------------------------------------------------------------
    function D.strategic()
        local parent = rows_parent
        local matches_, f, categories, category_counts, total = {}, ctx.faction(), {}, {}, 0
        if ui.search_open then
            draw_search(parent)
        else
            card(parent, 'strip', CX, 60, CW, 32, '', 'active')
            local hint = '原生招募窗口里招募；重复兵牌自动合并'
            local count=(M.mod_flags or 0)+(M.mod_candidates or 0)
            local ready=(M.preloaded or 0)>0
            local retry=not M.mod_scanning and (ready or M.mod_scan_warning or count>0)
            if M.mod_scanning then hint = '正在读取本次战役的 Mod 精英…'
            elseif ready then
                hint='已预加载 '..M.preloaded..' 个 Mod 精英'..(count>0 and (' · 补扫 '..count..' 个') or '')
                    ..(M.mod_scan_warning and ' · 部分数据不可读' or '')
            elseif M.preload_error then hint='预加载不可用 · 已恢复动态扫描 '..count..' 个'
            elseif count>0 then
                hint = count .. ' 个 Mod 兵种' ..
                    (M.mod_scan_warning and ' · 部分数据不可读' or ' · 全部阵营可搜索 Mod')
            elseif M.mod_scan_warning then hint = '部分兵种数据不可读，仍可使用原版精英' end
            local status=label(parent, 'strip_main', CX + 14, 64, CW - 28 - (retry and 106 or 56), 24, hint, 'muted')
            if M.preload_error then status:SetTooltipText(M.preload_error,true) end
            if retry then
                button(parent,'mod_rescan',CX+CW-100,62,44,28,ready and '补扫' or '重扫','chip'):SetTooltipText(
                    ready and '手动扫描目录外的 Mod 兵种。已预加载的兵种只走原生招募。'
                    or '重新读取清单和招募表，重试来源未确认的兵种。更换已启用的 Mod 后仍需重启游戏。',true)
            end
            button(parent, 'search_open', CX + CW - 50, 62, 44, 28, '搜索', 'chip')
        end
        for index, def in ipairs(STRATEGIC.units) do
            local name, own = ctx.strategic_name(def), ctx.regiment_belongs(def, f)
            local added = def.mod and M.native_enabled and M.native_selected[def.id]
            if (not ui.own_regiments or own or def.local_pool or added) and ctx.regiment_owned(def) then
                local category = def.category or 'other'
                categories[category] = {id = category, label = def.category_label or '其他', order = def.category_order or 999}
                if ui.query == '' or literal_find(name, ui.query, 1, true) or literal_find(def.id, ui.query, 1, true)
                    or (def.shanhai and literal_find('山海池', ui.query, 1, true))
                    or (def.mod and literal_find('mod ' .. def.mod:lower(), ui.query:lower(), 1, true)) then
                    total = total + 1
                    category_counts[category] = (category_counts[category] or 0) + 1
                    if ui.strategic_category == 'all' or ui.strategic_category == category then
                        matches_[#matches_ + 1] = {index = index, def = def, name = name, own = own}
                    end
                end
            end
        end
        table.sort(matches_, function(a, b)
            if ui.strategic_sort ~= 'category' then
                local av, bv = a.def[ui.strategic_sort] or 0, b.def[ui.strategic_sort] or 0
                if av ~= bv then return av > bv end
            end
            local ao, bo = a.def.category_order or 999, b.def.category_order or 999
            if ao ~= bo then return ao < bo end
            local ac, bc = a.def.category or 'other', b.def.category or 'other'
            if ac ~= bc then return ac < bc end
            return a.def.id < b.def.id
        end)
        button(parent, 'native_toggle', CX, 98, CW, 26,
            M.native_enabled and '● 原生精英无限招募：已开启' or '○ 开启原生精英无限招募', M.native_enabled and 'enabled' or 'active')
        button(parent, 'strategy_filter', CX, 128, 132, 24, ui.own_regiments and '本阵营精英 ▼' or '全部阵营 ▼', 'chip')
        local category_name = ui.strategic_category == 'all' and '全部类别' or (categories[ui.strategic_category] and categories[ui.strategic_category].label or '其他')
        local sort_labels = {recruitment_cost = '招募费用 ↓', upkeep_cost = '维护费 ↓', category = '原生类别'}
        button(parent, 'strategy_categories', CX + 138, 128, 128, 24, category_name .. (ui.overlay == 'category' and ' ▲' or ' ▼'), 'chip')
        button(parent, 'strategy_sort', CX + 272, 128, CW - 272 - 66, 24, sort_labels[ui.strategic_sort], 'chip')
        label(parent, 'strategy_pages', CX + CW - 62, 128, 62, 24, #matches_ .. ' 项', 'quiet_right')
        if #matches_ == 0 then
            close_list()
            label(parent, 'strategy_empty', CX, ELITE_LIST_Y + 40, CW, 40, '无匹配项目；可清除搜索或切换类别/阵营', 'quiet_center')
        else
            local pages = math.max(1, math.ceil(#matches_ / LIST_PAGE_SIZE))
            ui.strategic_page = math.max(1, math.min(ui.strategic_page, pages))
            local first_idx = (ui.strategic_page - 1) * LIST_PAGE_SIZE + 1
            local last_idx = math.min(#matches_, first_idx + LIST_PAGE_SIZE - 1)
            local shown_count = last_idx - first_idx + 1
            local list_bottom = pages > 1 and (K.CONTENT_BOTTOM - 34) or K.CONTENT_BOTTOM
            local ids = {}
            for i = first_idx, last_idx do ids[#ids + 1] = tostring(matches_[i].index) end
            open_list('elite:' .. ui.strategic_page .. ':' .. table.concat(ids, ','), shown_count * ELITE_ROW_H - ROW_GAP, ELITE_LIST_Y, list_bottom, ELITE_ROW_H)
            in_list(function()
                for i = first_idx, last_idx do
                    local slot = i - first_idx + 1
                    local item = matches_[i]
                    local y = ELITE_LIST_Y + (slot - 1) * ELITE_ROW_H
                    local excluded = item.own and M.native_excluded and M.native_excluded[item.def.id] or false
                    local selected = M.native_enabled and (item.own and not excluded or (not item.own and M.native_selected[item.def.id] == true))
                    local queued = selected and M.native_syncing and not (M.native_ready and M.native_ready[item.def.native_key])
                    local signature = table.concat({item.def.id, item.name, item.def.category_label or '', item.def.unit_type or '',
                        tostring(item.def.recruitment_cost),tostring(item.def.upkeep_cost),item.def.price_hint or '',
                        tostring(item.def.can_stock), tostring(item.def.mod), tostring(item.def.local_pool),
                        tostring(M.native_enabled), tostring(selected), tostring(queued), tostring(M.busy), tostring(item.def.dynamic), tostring(item.def.custom), tostring(item.def.pool_error)}, '|')
                    list_row('elite_' .. item.index, y, 60, signature, function(holder)
                        card(holder, 'strategy_card_' .. slot, CX, y, ROW_W, 60, '', selected and 'enabled' or 'active')
                        local icon = K.icon(holder, 'strategy_icon_' .. slot, CX + 6, y + 4, 28, 56)
                        if item.def.icon and item.def.icon ~= '' then icon:SetImagePath(item.def.icon, 0, false) end
                        local category = item.def.category_label or '其他'
                        local price = item.def.price_hint or ('基础招募费 ' .. tostring(item.def.recruitment_cost or 0))
                        local tooltip = item.name .. '\n' .. price .. ' · 基础维护费 ' .. tostring(item.def.upkeep_cost or 0) .. '\n费用不含领主、科技与阵营修正，并非战斗力评分\n' .. category .. ' · ' .. (item.def.unit_type or '') .. '\n' .. (item.def.details or '')
                        if item.def.mod then tooltip = tooltip .. '\n来源 Mod · ' .. item.def.mod .. (item.def.shanhai and ' · 山海池' or '') end
                        icon:SetTooltipText(tooltip, true)
                        local name_ui = label(holder, 'strategy_name_' .. slot, CX + 42, y + 3, ROW_W - 48, 25, item.name, 'body')
                        name_ui:SetTooltipText(tooltip, true)
                        if item.def.runtime or item.def.preloaded then
                            local dynamic=selected and item.def.dynamic
                            local problem=selected and item.def.pool_error
                            if dynamic and item.def.price_hint then
                                local hint=label(holder,'strategy_info_'..slot,CX+42,y+31,ROW_W-162,26,
                                    item.def.price_notice,'quiet')
                                hint:SetTooltipText(item.def.price_hint,true)
                            elseif dynamic then
                                local buy=button(holder, 'mod_buy_'..item.def.id, CX+42, y+31, ROW_W-162, 26,
                                    '动态招募 · '..tostring(item.def.recruitment_cost)..' 金', 'active')
                                buy:SetTooltipText(dynamic..'。按基础招募费向选中领主加入一队，不消耗原池库存。',true)
                            else
                                local info=problem and (item.def.missing_source and '来源未确认 · 请重扫' or '原池登记异常')
                                    or (item.def.preloaded and ((item.def.shanhai and '山海池' or '预加载')..' · '..item.def.recruitment_cost..' 金'))
                                    or (selected and item.def.custom and 'Mod 专属招募池')
                                    or category .. (item.def.local_pool and ' · 本阵营' or ' · 跨阵营')
                                local tag=label(holder, 'strategy_info_' .. slot, CX + 42, y + 31, ROW_W - 162, 26, info, 'quiet')
                                if problem then tag:SetTooltipText(problem,true) end
                            end
                            local auto = button(holder, 'mod_stock_' .. item.def.id, CX + ROW_W - 112, y + 31, 104, 26,
                                queued and '登记中…' or (problem and '取消加入' or (selected and '移出招募池' or '加入招募池')), selected and not problem and 'enabled' or 'active')
                            auto:SetTooltipText(item.def.preloaded and '使用独立精英池，库存补至 20。请保留本档对应的预加载包和原 Mod。'
                                or problem and (problem..'。点击取消后可以重新登记。') or '有组兵种使用原招募池，解除本方事件锁、提高上限并补至20。缺组时转入动态招募。移出撤销加成，不恢复事件锁。',true)
                        else
                            label(holder, 'strategy_info_' .. slot, CX + 42, y + 31, ROW_W - 162, 26,
                                '招募 ' .. tostring(item.def.recruitment_cost or 0) .. ' · 维护 ' .. tostring(item.def.upkeep_cost or 0), 'quiet')
                            button(holder, 'strategy_do_' .. item.index, CX + ROW_W - 112, y + 31, 104, 26,
                                queued and '登记中…' or (selected and '移出招募池' or '加入招募池'), selected and 'enabled' or 'active')
                        end
                    end)
                end
            end)
            if pages > 1 then
                local py = K.CONTENT_BOTTOM - 30
                button(parent, 'strategy_prev', CX, py, 64, 26, '上页', 'chip'):SetDisabled(ui.strategic_page == 1)
                label(parent, 'strategy_page_info', CX + 68, py, CW - 136, 26, ui.strategic_page .. ' / ' .. pages, 'quiet_center')
                button(parent, 'strategy_next', CX + CW - 64, py, 64, 26, '下页', 'chip'):SetDisabled(ui.strategic_page == pages)
            end
        end
        if ui.overlay == 'category' then
            local options = {}
            for _, category in pairs(categories) do options[#options + 1] = category end
            table.sort(options, function(a, b) return a.order == b.order and a.id < b.id or a.order < b.order end)
            table.insert(options, 1, {id = 'all', label = '全部类别'})
            local my, mh = 154, math.ceil(#options / 2) * 34 + 12
            overlay_parent = label(panel, 'category_overlay', CX, my, CW, mh, '')
            card(overlay_parent, 'category_background', CX, my, CW, mh, '', 'raise')
            local bw = (CW - 18) / 2
            for i, option in ipairs(options) do
                local count = option.id == 'all' and total or (category_counts[option.id] or 0)
                button(overlay_parent, 'strategycat_' .. option.id,
                    CX + 6 + ((i - 1) % 2) * (bw + 6), my + 6 + math.floor((i - 1) / 2) * 34,
                    bw, 30, option.label .. ' · ' .. count, ui.strategic_category == option.id and 'chip_on' or 'chip')
            end
            overlay_parent:PropagatePriority(230)
        end
    end

    -- ------------------------------------------------------------------
    -- Ancillaries: cross-faction purple/crafted/rare dispenser.
    -- ------------------------------------------------------------------
    local ANC_SLOT_ORDER = {
        {id = 'all', label = '全部部位'},
        {id = 'weapon', label = '武器'},
        {id = 'armour', label = '护甲'},
        {id = 'talisman', label = '护符'},
        {id = 'enchanted_item', label = '魔法物品'},
        {id = 'arcane_item', label = '奥术物品'},
        {id = 'banner', label = '战旗'},
        {id = 'follower', label = '随从'},
    }
    local ANC_RARITIES = {
        {id = 'all', label = '全部品质'},
        {id = 'crafted', label = '锻造金装'},
        {id = 'legendary', label = '传奇紫装'},
        {id = 'rare', label = '稀有蓝装'},
        {id = 'custom', label = '自定义'},
    }

    function D.ancillaries()
        local parent = rows_parent
        local f = ctx.faction()
        local anc = ctx.ancillaries and ctx.ancillaries() or nil
        local list_src = STRATEGIC.ancillaries or {}
        if ui.search_open then
            draw_search(parent)
        else
            card(parent, 'strip', CX, 60, CW, 32, '', 'active')
            label(parent, 'strip_main', CX + 12, 64, CW - 178, 24,
                M.selected_cqi and '已选中角色，直接穿戴' or '未选中角色，发入宝库', 'muted')
            local scan=button(parent,'anc_scan',CX+CW-148,62,92,28,M.gear_scanning and '扫描中' or '重扫装备','chip')
            scan:SetDisabled(M.gear_scanning==true)
            scan:SetTooltipText(M.gear_scan_status or '无需预加载包即可扫描本局装备。退出游戏后打开「Mod 预加载」核对并生成。',true)
            button(parent, 'search_open', CX + CW - 50, 62, 44, 28, '搜索', 'chip')
        end

        local matches_, slot_counts, total, custom = {}, {}, 0, false
        for index, def in ipairs(list_src) do
            if def.rarity == 'custom' then custom = true end
            local usable = not ui.own_ancillaries or (anc and anc.can_faction_use(def, f))
            if usable and (ui.anc_rarity == 'all' or def.rarity == ui.anc_rarity) then
                local name = def.label or def.id
                if ui.query == '' or literal_find(name, ui.query, 1, true)
                    or literal_find(def.id, ui.query, 1, true)
                    or literal_find(def.rarity_label or '', ui.query, 1, true)
                    or (def.details and literal_find(def.details, ui.query, 1, true)) then
                    total = total + 1
                    local slot_key = def.slot or 'weapon'
                    slot_counts[slot_key] = (slot_counts[slot_key] or 0) + 1
                    if ui.anc_slot == 'all' or ui.anc_slot == slot_key then
                        matches_[#matches_ + 1] = {index = index, def = def, name = name}
                    end
                end
            end
        end

        -- Mod rows are appended after the base catalog. Sort display rows only:
        -- the click handler must still receive the original catalog index.
        if ui.anc_sort == 'slot' or (M.gear_count or 0) > 0 then
            table.sort(matches_, function(a, b)
                local ao, bo = a.def.slot_order or 99, b.def.slot_order or 99
                if ui.anc_sort == 'slot' and ao ~= bo then return ao < bo end
                local ar, br = a.def.rarity_rank or 0, b.def.rarity_rank or 0
                if ar ~= br then return ar > br end
                if ui.anc_sort == 'slot' then return a.def.id < b.def.id end
                if (a.def.mod ~= nil) ~= (b.def.mod ~= nil) then return a.def.mod ~= nil end
                return a.index < b.index
            end)
        end

        local count = custom and #ANC_RARITIES or #ANC_RARITIES - 1
        local rw = (CW - (count - 1) * 6) / count
        for i = 1, count do
            local rar = ANC_RARITIES[i]
            button(parent, 'anc_rarity_' .. rar.id, CX + (i - 1) * (rw + 6), 98, rw, 26,
                rar.label, ui.anc_rarity == rar.id and 'chip_on' or 'chip')
        end

        local slot_name = '全部部位'
        for _, opt in ipairs(ANC_SLOT_ORDER) do
            if opt.id == ui.anc_slot then slot_name = opt.label; break end
        end
        button(parent, 'anc_faction', CX, 128, 132, 24, ui.own_ancillaries and '本阵营可用 ▼' or '全部派系 ▼', 'chip')
        button(parent, 'anc_slots', CX + 138, 128, 128, 24, slot_name .. (ui.overlay == 'anc_slot' and ' ▲' or ' ▼'), 'chip')
        button(parent, 'anc_sort', CX + 272, 128, CW - 272 - 66, 24, ui.anc_sort == 'slot' and '部位排序' or '品质优先 ↓', 'chip')
        label(parent, 'anc_pages', CX + CW - 62, 128, 62, 24, #matches_ .. ' 项', 'quiet_right')

        if #matches_ == 0 then
            close_list()
            label(parent, 'anc_empty', CX, ELITE_LIST_Y + 40, CW, 40, '无匹配神器；可切换全部派系、品质或部位', 'quiet_center')
        else
            local pages = math.max(1, math.ceil(#matches_ / LIST_PAGE_SIZE))
            ui.anc_page = math.max(1, math.min(ui.anc_page, pages))
            local first_idx = (ui.anc_page - 1) * LIST_PAGE_SIZE + 1
            local last_idx = math.min(#matches_, first_idx + LIST_PAGE_SIZE - 1)
            local shown_count = last_idx - first_idx + 1
            local list_bottom = pages > 1 and (K.CONTENT_BOTTOM - 34) or K.CONTENT_BOTTOM
            local ids = {}
            for i = first_idx, last_idx do ids[#ids + 1] = tostring(matches_[i].index) end
            open_list('anc:' .. ui.anc_page .. ':' .. table.concat(ids, ','), shown_count * ELITE_ROW_H - ROW_GAP, ELITE_LIST_Y, list_bottom, ELITE_ROW_H)
            in_list(function()
                for i = first_idx, last_idx do
                    local slot = i - first_idx + 1
                    local item = matches_[i]
                    local y = ELITE_LIST_Y + (slot - 1) * ELITE_ROW_H
                    local owned = anc and anc.owned(item.def, f) or 0
                    local btn_label = M.selected_cqi and '赐予角色' or '发入宝库'
                    local signature = tostring(owned)
                    local row = list_row('anc_' .. item.index, y, 60, signature, function(holder)
                        card(holder, 'anc_card_' .. item.index, CX, y, ROW_W, 60, '', owned > 0 and 'enabled' or 'active')
                        if item.def.frame and item.def.frame ~= '' then
                            local frame_ui = K.icon(holder, 'anc_frame_' .. item.index, CX + 6, y + 10, 40, 40)
                            frame_ui:SetImagePath(item.def.frame, 0, false)
                        end
                        local icon = K.icon(holder, 'anc_icon_' .. item.index, CX + 10, y + 14, 32, 32)
                        if item.def.icon and item.def.icon ~= '' then icon:SetImagePath(item.def.icon, 0, false) end
                        local tooltip = item.name .. '\n' .. (item.def.rarity_label or '') .. ' · ' .. (item.def.slot_label or '')
                            .. (owned > 0 and (' · 已拥有 ' .. tostring(owned)) or '')
                            .. '\n' .. (item.def.details or '')
                        icon:SetTooltipText(tooltip, true)
                        local name_ui = label(holder, 'anc_name_' .. item.index, CX + 52, y + 3, ROW_W - 58, 25, item.name, 'body')
                        name_ui:SetTooltipText(tooltip, true)
                        local meta_str = (item.def.rarity_short or '传奇') .. ' · ' .. (item.def.slot_label or '装备')
                            .. (item.def.mod and ' · Mod' or '')
                            .. (owned > 0 and (' · 已有' .. tostring(owned)) or '')
                        label(holder, 'anc_info_' .. item.index, CX + 52, y + 31, ROW_W - 160, 26, meta_str, 'quiet')
                        local do_btn = button(holder, 'anc_do_' .. item.index, CX + ROW_W - 104, y + 31, 96, 26,
                            btn_label, 'accent')
                        do_btn:SetDisabled(M.busy)
                        return {btn = do_btn, label = btn_label, busy = M.busy}
                    end)
                    if row and row.btn then
                        if row.label ~= btn_label then
                            refit(row.btn, btn_label, 'accent')
                            row.label = btn_label
                        end
                        if row.busy ~= M.busy then
                            row.btn:SetDisabled(M.busy)
                            row.busy = M.busy
                        end
                    end
                end
            end)
            if pages > 1 then
                local py = K.CONTENT_BOTTOM - 30
                button(parent, 'anc_prev', CX, py, 64, 26, '上页', 'chip'):SetDisabled(ui.anc_page == 1)
                label(parent, 'anc_page_info', CX + 68, py, CW - 136, 26, ui.anc_page .. ' / ' .. pages, 'quiet_center')
                button(parent, 'anc_next', CX + CW - 64, py, 64, 26, '下页', 'chip'):SetDisabled(ui.anc_page == pages)
            end
        end

        if ui.overlay == 'anc_slot' then
            local my, mh = 154, math.ceil(#ANC_SLOT_ORDER / 2) * 34 + 12
            overlay_parent = label(panel, 'anc_slot_overlay', CX, my, CW, mh, '')
            card(overlay_parent, 'anc_slot_background', CX, my, CW, mh, '', 'raise')
            local bw = (CW - 18) / 2
            for i, option in ipairs(ANC_SLOT_ORDER) do
                local count = option.id == 'all' and total or (slot_counts[option.id] or 0)
                button(overlay_parent, 'ancslot_' .. option.id,
                    CX + 6 + ((i - 1) % 2) * (bw + 6), my + 6 + math.floor((i - 1) / 2) * 34,
                    bw, 30, option.label .. ' · ' .. count, ui.anc_slot == option.id and 'chip_on' or 'chip')
            end
            overlay_parent:PropagatePriority(230)
        end
    end

    -- ------------------------------------------------------------------
    -- Overlays over the content column: preset preview and scale picker.
    -- ------------------------------------------------------------------
    local function preset_items(kind)
        local items = {}
        for _, pair in ipairs(ctx.presets[kind]) do
            local def = definitions[pair[1]]
            if def then
                local ok, active, actual = row_state(def)
                items[#items + 1] = {def = def, value = pair[2], active = ok and active, actual = actual}
            end
        end
        return items
    end

    function D.preset_overlay(kind)
        local title = kind == 'campaign' and '战役发育预设' or '精锐战斗预设'
        local items = preset_items(kind)
        local top, bottom = 60, K.CONTENT_BOTTOM
        overlay_parent = label(panel, 'preset_overlay', CX, top, CW, bottom - top, '')
        card(overlay_parent, 'preset_background', CX, top, CW, bottom - top, '', 'raise')
        local overwritten = 0
        for _, it in ipairs(items) do
            if it.active and not it.def.toggle and math.abs((it.actual or 0) - it.value) > 0.001 then overwritten = overwritten + 1 end
        end
        label(overlay_parent, 'preset_title', CX + 14, top + 8, CW - 28, 28, title .. ' · ' .. #items .. ' 项', 'title')
        label(overlay_parent, 'preset_note', CX + 14, top + 36, CW - 28, 20,
            overwritten > 0 and ('将覆盖已设置的 ' .. overwritten .. ' 项；应用后可撤销') or '部队加成只在手动战斗生效；应用后可撤销', 'hint')
        local y = top + 62
        local row_h = math.min(26, math.floor((bottom - 48 - y) / math.max(1, #items)))
        for i, it in ipairs(items) do
            local shown = it.def.toggle and '开启' or (tostring(it.value) .. it.def.unit)
            local note = ''
            if it.active and not it.def.toggle and math.abs((it.actual or 0) - it.value) > 0.001 then
                note = '覆盖 ' .. tostring(it.actual) .. it.def.unit
            elseif it.active then
                note = '已生效'
            end
            card(overlay_parent, 'preset_row_' .. i, CX + 10, y, CW - 20, row_h - 2, '', it.active and 'enabled' or 'active')
            label(overlay_parent, 'preset_name_' .. i, CX + 20, y, CW * 0.5 - 20, row_h - 2, it.def.short or it.def.label, 'body')
            label(overlay_parent, 'preset_old_' .. i, CX + CW * 0.5, y, CW * 0.5 - 110, row_h - 2, note, 'quiet_right')
            label(overlay_parent, 'preset_val_' .. i, CX + CW - 110, y, 90, row_h - 2, shown, 'accent_right')
            y = y + row_h
        end
        button(overlay_parent, 'preset_apply', CX + CW - 10 - 140, bottom - 40, 140, 32, '应用 ' .. title, 'accent'):SetDisabled(M.busy)
        button(overlay_parent, 'preset_cancel', CX + CW - 10 - 140 - 8 - 72, bottom - 40, 72, 32, '取消', 'active')
        overlay_parent:PropagatePriority(230)
    end

    function D.scale_overlay()
        local top, mh = 52, 6 + 2 * 36 + 34
        overlay_parent = label(panel, 'scale_overlay', CX, top, CW, mh, '')
        card(overlay_parent, 'scale_background', CX, top, CW, mh, '', 'raise')
        label(overlay_parent, 'scale_title', CX + 12, top + 6, CW - 24, 24,
            '界面缩放 · 检测到 ' .. tostring(math.floor((K.info.auto or 1) * 100 + 0.5)) .. '%', 'muted')
        local bw = (CW - 12 - 2 * 6) / 3
        for i, step in ipairs(K.UI_SCALE_STEPS) do
            local text = step > 0 and (tostring(math.floor(step * 100 + 0.5)) .. '%') or '自动'
            button(overlay_parent, 'scale_' .. i, CX + 6 + ((i - 1) % 3) * (bw + 6), top + 34 + math.floor((i - 1) / 3) * 36,
                bw, 30, text, math.abs(step - K.pref) < 0.001 and 'chip_on' or 'chip')
        end
        overlay_parent:PropagatePriority(230)
    end

    function D.skill_editor()
        local e, parent = skill_editor, rows_parent
        local bottom = K.CONTENT_BOTTOM
        label(parent, 'route_title', CX, 60, CW, 26, '加点模板 · ' .. e.character_name, 'title')
        label(parent, 'route_hint', CX, 89, CW, 22, '同类型角色共用，依次学到 1 级。点已选项可移除。', 'hint')
        for i = 1, 3 do
            local key = e.keys[i]
            button(parent, 'route_remove_' .. i, CX, 116 + (i - 1) * 30, CW, 27,
                i .. '　' .. (key and (e.names[key] or key) or '待选择'), key and 'enabled' or 'active'):SetDisabled(not key)
        end
        button(parent, 'route_policy', CX, 210, CW, 28,
            e.policy == 'wait' and '目标未解锁：留点等待 ▼' or '目标未解锁：继续下一项 ▼', 'chip')
        local per_page = math.max(1, math.floor((bottom - 82 - 246) / 28))
        local pages = math.max(1, math.ceil(#e.options / per_page))
        e.page = math.max(1, math.min(e.page, pages))
        for row = 1, per_page do
            local index = (e.page - 1) * per_page + row
            local key = e.options[index]
            if not key then break end
            local used = false
            for _, chosen in ipairs(e.keys) do if chosen == key then used = true end end
            button(parent, 'route_pick_' .. index, CX, 246 + (row - 1) * 28, CW, 26,
                e.names[key], used and 'chip_on' or 'active'):SetDisabled(used or #e.keys >= 3)
        end
        button(parent, 'route_prev', CX, bottom - 76, 84, 28, '上一页', 'chip'):SetDisabled(e.page == 1)
        label(parent, 'route_page', CX + 86, bottom - 76, CW - 172, 28, e.page .. ' / ' .. pages, 'quiet_center')
        button(parent, 'route_next', CX + CW - 84, bottom - 76, 84, 28, '下一页', 'chip'):SetDisabled(e.page == pages)
        button(parent, 'route_clear', CX, bottom - 38, 100, 32, '清空模板', 'active')
        button(parent, 'route_cancel', CX + CW - 178, bottom - 38, 70, 32, '取消', 'active')
        button(parent, 'route_save', CX + CW - 102, bottom - 38, 102, 32, '保存模板', 'accent')
    end

    -- ------------------------------------------------------------------
    -- Render: everything inside the panel below the header, every time.
    -- ------------------------------------------------------------------
    local buff_groups = {'全部','近战','远程','冲锋','防御','抗性','士气','已选',
                         '机动','隐蔽','魔法','治疗','复活','经济','内政','军务'}
    function D.buffs()
        close_list()
        if #STRATEGIC.buffs == 0 then
            label(rows_parent, 'buff_unavailable', CX, 100, CW, 32, '特殊 Buff 暂停，已保留原有选择', 'quiet_center')
            label(rows_parent, 'buff_help', CX, 140, CW, 32, '请查看安装器日志，更新后重新适配。', 'quiet_center')
            return
        end
        draw_search(rows_parent)
        local buffs, results = ctx.buffs(), {}
        for i, group in ipairs(buff_groups) do
            local width = math.floor((CW + 4) / 8)
            button(rows_parent, 'buff_group_' .. i, CX + (i-1)%8*width, 98 + math.floor((i-1)/8)*30, width-4, 26, group,
                ui.buff_group == group and 'selected' or 'chip')
        end
        for index, def in ipairs(STRATEGIC.buffs) do
            if (ui.buff_group == '全部' or literal_find(def.tags, ui.buff_group, 1, true) or (ui.buff_group == '已选' and buffs.has(def)))
                and buff_matches(def, ui.query) then results[#results+1] = index end
        end
        local size = math.max(1, math.floor((K.FOOTER_Y - 196) / 54))
        local pages = math.max(1, math.ceil(#results / size))
        ui.buff_page = math.min(pages, math.max(1, ui.buff_page))
        local progress = ui.buff_page .. '/' .. pages
        label(rows_parent, 'buff_summary', CX, 159, CW-184, 26,
            #results .. '项  ' .. progress .. '页  已选' .. buffs.count(), 'quiet')
            :SetTooltipText('匹配 ' .. #results .. ' 项 · 第 ' .. progress .. ' 页 · 已选 ' .. buffs.count() .. ' 项', true)
        button(rows_parent, 'buff_prev', CX+CW-180, 159, 52, 26, '上页','chip'):SetDisabled(ui.buff_page == 1)
        button(rows_parent, 'buff_next', CX+CW-124, 159, 52, 26, '下页','chip'):SetDisabled(ui.buff_page == pages)
        button(rows_parent, 'buff_clear', CX+CW-68, 159, 68, 26, '全关','active'):SetDisabled(M.busy or buffs.count()==0)
        if #results == 0 then label(rows_parent,'buff_empty',CX,206,CW,30,'没有匹配项，请换个关键词或分类','hint') end
        for slot = 1, size do
            local index = results[(ui.buff_page-1)*size + slot]
            if not index then break end
            local def, y = STRATEGIC.buffs[index], 192 + (slot-1)*54
            local on = buffs.has(def)
            local tip = def.label .. ' · ' .. def.tags .. '\n' .. def.hint .. '\n' .. def.key .. '\n' ..
                (def.mod and ('来源 Mod · ' .. def.mod .. '\n') or '') ..
                (def.attr and '手动战斗中生效，可在战斗面板切换' or def.ability and
                 '进战前勾选，仅补足未生效的增益。关闭后保留原生效果' or '战役中持续生效')
            card(rows_parent, 'buff_row_'..index, CX,y,CW,50,'',on and 'enabled' or 'active')
            label(rows_parent, 'buff_name_'..index,CX+10,y+1,CW-94,24,def.group .. ' · ' .. def.label,'body'):SetTooltipText(tip,true)
            label(rows_parent, 'buff_hint_'..index,CX+10,y+24,CW-94,23,def.hint,'hint'):SetTooltipText(tip,true)
            local b = button(rows_parent, 'buff_toggle_'..index,CX+CW-78,y+9,70,32,
                on and '✓ 已选' or '勾选', on and 'enabled' or 'chip')
            b:SetTooltipText(tip,true)
            b:SetDisabled(M.busy)
        end
    end

    local faction_view = create_faction_view(ctx, {section=section, number=group_digits, open=open_list,
        row=list_row, inside=in_list})
    local function render(navigation)
        if not panel then return end
        if root_key(core:get_ui_root()) ~= ui_root then create_ui(); return end
        ctx.faction()
        V.capture()
        faction_view.detach()
        K.set_origin(panel:Position())   -- the player may have dragged the panel
        if rows_parent then rows_parent:Destroy(); rows_parent = nil end
        if overlay_parent then overlay_parent:Destroy(); overlay_parent = nil end
        prune_controls()
        current_rows, search = {}, nil
        strategic_inputs = {}
        if not navigation or not cached_items then
            row_states = {}
            cached_items = ctx.active_items(row_states)
            local snapshot = cached_items
            later(200, function() if cached_items == snapshot then cached_items = nil end end)
        else
            -- Recheck the visible controls; a native effect may have changed between clicks.
            row_states = {}
        end
        local act_list = cached_items
        local total = #act_list - (M.full_map_pending and 1 or 0)

        if rail_count_ui then refit(rail_count_ui, tostring(total) .. ' 项', total > 0 and 'enabled' or 'active') end
        if launcher then
            refit(launcher, ui.visible and '◆ 修改器 [F9]' or ('◆ 修改器 · ' .. tostring(total)),
                ui.visible and 'selected' or (total > 0 and 'enabled' or 'active'))
        end
        for _, item in ipairs(PAGES) do
            local tab_btn = ctx.controls[PREFIX .. 'tab_' .. item.name]
            if tab_btn then refit(tab_btn, item.short or item.name, (not ui.collapsed and ui.group == item.name) and 'selected' or 'ghost') end
        end
        if ui.collapsed then return end
        if title_ui then
            local title = PAGES[ui.group].title
            if ui.sheet then
                title = M.full_map_pending and '生效与待重试' or '正在生效'
            elseif ui.spawn then title = '生成领主与英雄 · 试用'
            elseif ui.group == '神器' then
                local state
                if M.gear_count == false then
                    state = '目录异常'
                elseif M.gear_count == nil then
                    if M.gear_missing_reason == 'pack_not_enabled' then
                        state = '未预加载（未勾选）'
                    elseif M.gear_missing_reason == 'no_gear_option' then
                        state = '未预加载（未选装备）'
                    else
                        state = '未预加载'
                    end
                else
                    state = tostring(M.gear_count) .. ' 件'
                end
                title = '神器 · Mod 装备 ' .. state
            end
            refit(title_ui, title)
            local gear_tip = 'Mod 件数为本局加载总数，不受筛选影响。缺少装备时请退出游戏，勾选装备并刷新预加载包，在启动器启用独立包和原 Mod。'
            if M.gear_count == nil then
                if M.gear_missing_reason == 'pack_not_enabled' then
                    gear_tip = '检测到 data/wh3pt_mod_elites.pack 已生成，但本局未加载。请退出游戏并在当前启动器/TWMM 中勾选启用 wh3pt_mod_elites.pack。'
                elseif M.gear_missing_reason == 'no_gear_option' then
                    gear_tip = '预加载包已启用，但未包含装备目录。请退出游戏，打开「Mod 预加载」勾选「装备（试用）」并刷新。'
                end
            end
            K.tooltip(title_ui, ui.group == '神器' and not ui.sheet and gear_tip or '')
        end
        if status_ui then
            local w = ui.undo and (CW - 16 - 70) or (CW - 16)
            K.set_size(status_ui, px(w), px(30))
            local m_ok = pcall(function() refit(status_ui, M.status, M.status_error and 'danger' or 'muted') end)
            if not m_ok then status_ui:SetStateText(tostring(M.status)) end
        end
        if status_dot_ui then
            K.set_state(status_dot_ui, (M.busy or M.native_syncing) and 'busy_dot' or (M.status_error and 'danger_dot' or 'ok_dot'))
        end

        rows_parent = label(panel, 'rows', CX, 56, CW, K.FOOTER_Y - 4 - 56, '')
        if ui.undo then
            button(rows_parent, 'undo', CX + CW - 62, K.FOOTER_Y + 9, 62, 28, '撤销', 'enabled'):SetDisabled(M.busy)
        end
        if ui.overlay == 'skill_template' and skill_editor then
            close_list()
            D.skill_editor()
        elseif ui.sheet then
            D.active_sheet(act_list)
        elseif ui.spawn then
            D.characters()
        elseif ui.group == '总览' then
            D.home(act_list)
        elseif ui.group == '阵营专属' then
            faction_view.draw(rows_parent)
        elseif ui.group == '精英' then
            D.strategic()
        elseif ui.group == '特殊Buff' then
            D.buffs()
        elseif ui.group == '神器' then
            D.ancillaries()
        else
            D.strip(rows_parent)
            D.catalog()
        end
        if ui.overlay == 'preset_campaign' then D.preset_overlay('campaign')
        elseif ui.overlay == 'preset_battle' then D.preset_overlay('battle')
        elseif ui.overlay == 'scale' then D.scale_overlay() end
    end
    V.render = render

    -- Remember typed text before the components holding it are rebuilt.
    function V.capture()
        faction_view.capture()
        for key, entry in pairs(strategic_inputs) do
            local text = entry.widget:GetStateText()
            if text ~= entry.initial then
                strategic_draft[key] = text
                local index = tonumber(string.match(key, '^resource_(%d+)$'))
                local def = index and STRATEGIC.resources[index]
                if def then cm:set_saved_value(ctx.setting('resource_' .. def.id, 'target'), text) end
            end
        end
        if search then ui.search_text = search:GetStateText() end
        for _, row in ipairs(current_rows) do
            if row.input then
                if row.is_cmd then
                    cmd_draft[row.def.id] = row.input:GetStateText()
                else
                    draft[row.def.id] = row.input:GetStateText()
                end
            end
        end
    end

    function V.show_status()
        if panel and root_key(core:get_ui_root()) ~= ui_root then create_ui(); return end
        if status_ui then
            local w = ui.undo and (CW - 16 - 70) or (CW - 16)
            K.set_size(status_ui, px(w), px(30))
            local ok = pcall(function() refit(status_ui, M.status, M.status_error and 'danger' or 'muted') end)
            if not ok then status_ui:SetStateText(tostring(M.status)) end
        end
        if status_dot_ui then
            K.set_state(status_dot_ui, (M.busy or M.native_syncing) and 'busy_dot' or (M.status_error and 'danger_dot' or 'ok_dot'))
        end
    end

    -- A draft the model changed (apply, preset, undo) is pushed into any input
    -- still on screen, so the next capture does not write the old text back.
    function V.sync_input(id)
        for _, row in ipairs(current_rows) do
            if row.def and row.def.id == id and row.input then row.input:SetStateText(tostring(draft[id])) end
        end
    end

    function V.sync_cmd_input(id)
        for _, row in ipairs(current_rows) do
            if row.is_cmd and row.def and row.def.id == id and row.input then row.input:SetStateText(tostring(cmd_draft[id])) end
        end
    end

    function V.refresh()
        if ui.visible and panel then ctx.guarded(render) end
    end

    -- ------------------------------------------------------------------
    -- Panel construction, placement and dragging.
    -- ------------------------------------------------------------------
    local function launcher_x(rw, lw)
        local ok, left = pcall(function()
            local tabs = type(find_uicomponent) == 'function'
                and find_uicomponent(core:get_ui_root(), 'hud_campaign', 'bar_small_top')
            if tabs then return (tabs:Position()) end
        end)
        if ok and type(left) == 'number' and left > rw * 0.5 then
            return math.max(0, left - px(K.LAUNCHER_CLEARANCE) - lw)
        end
        return math.max(0, rw - K.EDGE_RIGHT - lw - math.floor(rw * 0.16))
    end

    local function store_point(u, name)
        local x, y = u:Position()
        for axis, value in pairs({x=x, y=y}) do
            local key = PREFIX .. name .. '_' .. axis
            if cm:get_saved_value(key) ~= value then cm:set_saved_value(key, value) end
        end
    end

    local function left_home(u, name)
        local x, y = u:Position()
        local home = homes[name]
        if not home or math.abs(x - home[1]) + math.abs(y - home[2]) <= K.DRAG_SLOP then return false end
        homes[name] = {x, y}
        store_point(u, name)
        return true
    end

    local function place(u, name, default_x, default_y, max_x, max_y)
        local x, y = cm:get_saved_value(PREFIX .. name .. '_x'), cm:get_saved_value(PREFIX .. name .. '_y')
        if type(x) ~= 'number' or type(y) ~= 'number' then x, y = default_x, default_y end
        x, y = K.clamp(x, 0, max_x), K.clamp(y, 0, max_y)
        u:MoveTo(x, y)
        homes[name] = {x, y}
        if u.SetMoveable then pcall(function() u:SetMoveable(true) end) end
        return x, y
    end

    function V.detach()
        faction_view.detach()
        ui_root, cached_items, row_states = nil, nil, nil
        gen = gen + 1
        panel, launcher, rows_parent, overlay_parent, title_ui, rail_count_ui = nil, nil, nil, nil, nil, nil
        search, status_ui, status_dot_ui, list_ui = nil, nil, nil, nil
        current_rows, strategic_inputs = {}, {}
        ui.panel_controls = nil
        for k in pairs(ctx.controls) do ctx.controls[k] = nil end
        if K.clear_meta then K.clear_meta() end
    end

    create_ui = function()
        local root = core:get_ui_root()
        if not root then return end
        local current = root_key(root)
        if ui_root == current then
            if panel then left_home(panel, 'panel'); V.capture(); panel:Destroy() end
            if launcher then left_home(launcher, 'launcher'); launcher:Destroy() end
        end
        V.detach()
        ui_root = current
        local rw, rh = K.compute_scale(root)
        local panel_h = ui.collapsed and K.RAIL_H or K.PANEL_H
        local pw, ph = px(ui.collapsed and RAIL_W or DESIGN_W), px(panel_h)
        local lw, lh = px(K.LAUNCHER_W), px(K.LAUNCHER_H)

        launcher = K.make(root, 'open', 'ui/wh3pt/button', 'button', 0, 0, lw, lh,
            '◆ 修改器 [F9]', ui.visible and 'selected' or 'active')
        place(launcher, 'launcher', launcher_x(rw, lw), K.EDGE_TOP, rw - lw, rh - lh)
        ctx.controls[PREFIX .. 'open'] = launcher
        panel = K.make(root, 'panel', 'ui/wh3pt/card', 'card', 0, 0, pw, ph, '', 'panel_bg')
        K.set_origin(place(panel, 'panel', math.max(0, rw - K.EDGE_RIGHT - pw), K.EDGE_TOP + px(K.LAUNCHER_H + K.LAUNCHER_GAP),
            rw - pw, rh - ph))

        local inner_h = panel_h - 2 * FRAME_INSET
        card(panel, 'rail_bg', FRAME_INSET, FRAME_INSET, RAIL_W - FRAME_INSET * (ui.collapsed and 2 or 1), inner_h, '', 'rail_bg')
        card(panel, 'logo_box', (RAIL_W - 34) / 2, 10, 34, 34, '◆', 'logo')
        for i, item in ipairs(PAGES) do
            local tab = button(panel, 'tab_' .. item.name, 8, 56 + (i - 1) * 36, RAIL_W - 16, 32, item.short or item.name,
                (not ui.collapsed and ui.group == item.name) and 'selected' or 'ghost')
            if item.short then K.tooltip(tab, item.title) end
        end
        if ui.collapsed then
            rail_count_ui = button(panel, 'rail_count', 8, K.RAIL_H - 86, RAIL_W - 16, 30, '0 项', 'active')
            button(panel, 'collapse_rail', 8, K.RAIL_H - 48, RAIL_W - 16, 36, '‹', 'active')
        else
            rail_count_ui = button(panel, 'rail_count', 8, K.FOOTER_Y + 8, RAIL_W - 16, 30, '0 项', 'active')
            card(panel, 'rail_div', RAIL_W, FRAME_INSET, 1, inner_h, '', 'divider')
            title_ui = label(panel, 'title', CX, 12, CW - 156, 30, PAGES[ui.group].title, 'title')
            button(panel, 'ui_scale', CX + CW - 146, 13, 76, 28, K.scale_label(), 'ghost_page')
            button(panel, 'collapse', CX + CW - 64, 13, 30, 28, '—', 'active')
            button(panel, 'close', CX + CW - 30, 13, 30, 28, '×', 'active')
            card(panel, 'header_div', RAIL_W + 1, 51, DESIGN_W - RAIL_W - 1 - FRAME_INSET, 1, '', 'divider')
            card(panel, 'footer_div', RAIL_W + 1, K.FOOTER_Y, DESIGN_W - RAIL_W - 1 - FRAME_INSET, 1, '', 'divider')
            status_dot_ui = card(panel, 'status_dot', CX, K.FOOTER_Y + 19, 8, 8, '', M.status_error and 'danger_dot' or 'ok_dot')
            status_ui = label(panel, 'status', CX + 16, K.FOOTER_Y + 8, CW - 16, 30, M.status, M.status_error and 'danger' or 'muted')
        end
        ui.panel_controls = {}
        for k in pairs(ctx.controls) do ui.panel_controls[k] = true end

        render()
        panel:PropagatePriority(200)
        panel:SetVisible(ui.visible)
    end
    V.create_ui = create_ui

    -- ------------------------------------------------------------------
    -- Countdown for the two-step clear and the undo window.
    -- ------------------------------------------------------------------
    local function arm_clear()
        local token = gen
        ui.armed = {left = 4, token = token}
        local armed = ui.armed
        local function tick()
            later(1000, function()
                if ui.armed ~= armed or token ~= gen then return end
                armed.left = armed.left - 1
                if armed.left <= 0 then ui.armed = nil end
                if ui.visible then ctx.guarded(render) end
                if ui.armed then tick() end
            end)
        end
        tick()
    end

    local function offer_undo(title, snapshot)
        local token = {title = title, snapshot = snapshot}
        ui.undo = token
        later(12000, function()
            if ui.undo == token then
                ui.undo = nil
                if ui.visible then ctx.guarded(render) end
            end
        end)
    end

    local function close_panel()
        V.capture()
        if ui.spawn then ui.spawn.confirm=nil end
        ui.visible, ui.sheet, ui.overlay, ui.armed = false, false, nil, nil
        if panel then panel:SetVisible(false) end
        if launcher then refit(launcher, '◆ 修改器 [F9]', 'active') end
    end

    local function go_page(name)
        ui.spawn=nil
        ui.buff_page, ui.buff_group = 1, '全部'
        ui.strategic_page, ui.anc_page = 1, 1
        ui.group, ui.sheet, ui.overlay, ui.armed = name, false, nil, nil
        ui.query, ui.search_text, ui.search_open, ui.only_favourites = '', '', false, false
        if search then search:SetStateText('') end
    end

    -- ------------------------------------------------------------------
    -- Click routing. Ids keep their ASCII prefixes; the localized rest is
    -- never sliced by the native UTF-8 string functions.
    -- ------------------------------------------------------------------
    function V.click(id)
        if panel and root_key(core:get_ui_root()) ~= ui_root then create_ui() end
        local previous = ctx.faction_name()
        ctx.faction()
        if previous ~= ctx.faction_name() then
            render()
            ctx.message('已切换到当前玩家阵营，请重新选择操作')
            return
        end
        if ui.spawn and substring(id,1,11)~='spawn_make_' then
            ui.spawn.confirm=nil
            if id=='search_go' or id=='search_clear' then ui.spawn.page=1 end
        end
        if id == 'open' then
            if ui.visible then close_panel() else
                ui.visible, ui.sheet = true, false
                create_ui()
            end
            return
        elseif id == 'close' then
            close_panel(); return
        elseif id == 'collapse' or id == 'collapse_rail' then
            V.capture()
            ui.collapsed, ui.sheet, ui.overlay, ui.armed = not ui.collapsed, false, nil, nil
            create_ui()
            return
        elseif id == 'ui_scale' then
            V.capture()
            ui.overlay = ui.overlay ~= 'scale' and 'scale' or nil
        elseif substring(id, 1, 6) == 'scale_' then
            V.capture()
            local step = K.UI_SCALE_STEPS[tonumber(substring(id, 7)) or 1] or 0
            K.pref = step
            cm:set_saved_value(PREFIX .. 'ui_scale', step)
            ui.overlay = nil
            create_ui()
            ctx.message(step > 0 and ('界面缩放：' .. tostring(math.floor(step * 100 + 0.5)) .. '%')
                or ('界面缩放：自动（检测 ' .. tostring(math.floor((K.info.auto or 1) * 100 + 0.5)) .. '%）'))
            return
        elseif id == 'rail_count' or id == 'sheet_open' then
            V.capture()
            ui.overlay, ui.armed = nil, nil
            if ui.collapsed then
                ui.collapsed, ui.sheet = false, true
                create_ui()
                return
            end
            ui.sheet = id == 'sheet_open' or not ui.sheet
        elseif id == 'sheet_close' then
            ui.sheet, ui.armed = false, nil
        elseif id == 'favourites_only' then
            V.capture()
            ui.only_favourites = not ui.only_favourites
        elseif id == 'clear_filter' then
            V.capture()
            ui.only_favourites, ui.query, ui.search_text = false, '', ''
        elseif id=='spawn_open' and ui.group=='军队' and not ui.sheet then
            V.capture()
            go_page('军队')
            ui.spawn={source='本体',kind='领主',page=1}
        elseif ui.spawn and not ui.sheet and substring(id,1,6)=='spawn_' then
            V.capture()
            local s,api=ui.spawn,ctx.spawn()
            if id=='spawn_back' then go_page('军队')
            elseif id=='spawn_next' then s.page=s.page+1
            elseif id=='spawn_prev' then s.page=s.page-1
            elseif id=='spawn_scan' then s.source,s.page='Mod',1; api.scan()
            elseif id:match('^spawn_filter_[1-4]$') then
                local i=tonumber(id:match('(%d)$'))
                if i<=2 then s.source=i==1 and '本体' or 'Mod'
                else s.kind=i==3 and '领主' or '英雄' end
                s.page=1
                if s.source=='Mod' and not api.mods then api.scan() end
            elseif substring(id,1,11)=='spawn_make_' then
                local r=s.shown[substring(id,12)]
                if not r or api.pending or M.busy or (r.mod and api.scanning) then return end
                if s.confirm==r and s.anchor==M.selected_cqi then
                    s.confirm=nil
                    ctx.guarded(function() api.spawn(r,s.anchor) end)
                else
                    s.confirm,s.anchor=r,M.selected_cqi
                    ctx.message('请先备份存档，再次点击生成 · '..r.label)
                end
            end
        elseif id == 'search_open' then
            V.capture()
            ui.search_open = true
        elseif substring(id,1,4) == 'fac_' and ui.group == '阵营专属' and not ui.sheet and (not ui.overlay or ui.overlay == 'scale') then
            ui.overlay = nil
            V.capture()
            faction_view.click(id)
        elseif substring(id,1,5) == 'buff_' and ui.group == '特殊Buff' and not ui.sheet then
            V.capture()
            if id == 'buff_next' then ui.buff_page = ui.buff_page + 1
            elseif id == 'buff_prev' then ui.buff_page = ui.buff_page - 1
            elseif id:match('^buff_group_') then
                ui.buff_page, ui.buff_group = 1, buff_groups[tonumber(substring(id,12))] or '全部'
            elseif not M.busy then
                if id == 'buff_clear' then
                    ctx.buffs().apply({})
                    ctx.message('特殊 Buff 已全部关闭')
                elseif id:match('^buff_toggle_(%d+)$') then
                    ctx.buffs().toggle(tonumber(id:match('^buff_toggle_(%d+)$')))
                end
            end
        elseif id == 'search_go' then
            ui.buff_page, ui.strategic_page, ui.anc_page = 1, 1, 1
            ui.overlay = nil
            if search then ui.search_text = search:GetStateText(); ui.query = ui.search_text end
            ui.sheet = false
        elseif id == 'search_clear' or id == 'empty_clear' then
            ui.buff_page, ui.strategic_page, ui.anc_page = 1, 1, 1
            ui.overlay = nil
            if ui.query == '' and ui.search_text == '' then ui.search_open = false end
            ui.query, ui.search_text = '', ''
            if search then search:SetStateText('') end
        elseif id == 'profile_save' or id == 'profile_load' then
            local ok = ctx.guarded(function() ctx.profile(id == 'profile_save', offer_undo) end)
            if not ok or M.busy then render() end
            return
        elseif id == 'clear' then
            if ui.armed then
                ui.armed = nil
                offer_undo('全关', ctx.snapshot())
                ctx.clear_all()
                return
            end
            arm_clear()
        elseif id == 'undo' then
            local token = ui.undo
            if token then
                local ok = ctx.guarded(function()
                    ctx.restore(token.snapshot, token.title, false, function() ui.undo = nil end)
                end)
                if not ok then render() end
                return
            end
        elseif substring(id, 1, 5) == 'gold_' then
            ctx.command('treasury', substring(id, 6))
            return
        elseif substring(id, 1, 4) == 'off_' then
            local key = substring(id, 5)
            if definitions[key] then ctx.apply(key, false, draft[key]); return end
            if key == 'faction_special' and not M.busy then
                ctx.faction_actions().apply({})
                ctx.message('已关闭阵营保底和加成，一次性修改保留')
            elseif key == 'buffs' and not M.busy then ctx.buffs().apply({})
            elseif key == 'native_ror' then ctx.native_toggle(false)
            elseif key == 'full_map' then ctx.command(key, false); return
            elseif key == 'auto_upgrade' and ctx.auto_upgrade() then ctx.auto_upgrade().toggle(false)
            elseif key == 'points_per_rank' then ctx.command(key, '1'); return
            elseif key == 'auto_skills' and ctx.auto_skills() then ctx.auto_skills().toggle(false)
            elseif key == 'mortarchs' and ctx.mortarchs() then ctx.mortarchs().toggle(false)
            elseif key == 'teleport' and ctx.teleport and ctx.teleport() then ctx.teleport().toggle(false) end
        elseif id == 'native_toggle' then
            ctx.native_toggle(not M.native_enabled)
        elseif id=='mod_rescan' then
            ctx.mod_rescan()
        elseif substring(id,1,8)=='mod_buy_' then
            ctx.mod_buy(substring(id,9))
            return
        elseif id=='dynamic_prev' or id=='dynamic_next' then
            ctx.elite_tabs().move(id=='dynamic_next' and 1 or -1)
            ctx.arrange_native_cards()
            return
        elseif substring(id, 1, 10) == 'elite_tab_' then
            ctx.elite_tabs().select(substring(id, 11))
            ctx.arrange_native_cards()
            return
        elseif id == 'resource_prev' or id == 'resource_next' then
            V.capture(); ui.home_resource_page = math.max(1, ui.home_resource_page + (id == 'resource_next' and 1 or -1))
        elseif substring(id, 1, 12) == 'resource_do_' then
            V.capture()
            local index = tonumber(substring(id, 13))
            local key = 'resource_' .. index
            local entry = strategic_inputs[key]
            local raw = strategic_draft[key] or (entry and entry.initial)
            strategic_draft[key] = nil
            strategic_inputs[key] = nil
            local def = STRATEGIC.resources[index]
            if def then cm:clear_saved_value(ctx.setting('resource_' .. def.id, 'target')) end
            ctx.set_resource(index, raw); return
        elseif id == 'strategy_prev' or id == 'strategy_next' then
            V.capture(); ui.overlay = nil
            ui.strategic_page = math.max(1, ui.strategic_page + (id == 'strategy_next' and 1 or -1))
        elseif id == 'strategy_filter' then
            V.capture(); ui.own_regiments = not ui.own_regiments
            ui.strategic_category, ui.strategic_page, ui.overlay = 'all', 1, nil
        elseif id == 'strategy_sort' then
            V.capture(); ui.strategic_sort = ui.strategic_sort == 'recruitment_cost' and 'upkeep_cost' or ui.strategic_sort == 'upkeep_cost' and 'category' or 'recruitment_cost'
            ui.strategic_page, ui.overlay = 1, nil
        elseif id == 'strategy_categories' then
            V.capture(); ui.overlay = ui.overlay ~= 'category' and 'category' or nil
        elseif substring(id, 1, 12) == 'strategycat_' then
            V.capture(); ui.strategic_category = substring(id, 13)
            ui.strategic_page, ui.overlay = 1, nil
        elseif substring(id, 1, 10) == 'mod_stock_' then
            V.capture()
            ctx.mod_stock(substring(id, 11))
        elseif substring(id, 1, 12) == 'strategy_do_' then
            V.capture()
            ctx.native_select(tonumber(substring(id, 13)))
        elseif id == 'anc_prev' or id == 'anc_next' then
            V.capture(); ui.overlay = nil
            ui.anc_page = math.max(1, ui.anc_page + (id == 'anc_next' and 1 or -1))
        elseif id == 'anc_scan' then
            V.capture(); ctx.gear_rescan()
        elseif id == 'anc_faction' then
            V.capture(); ui.own_ancillaries = not ui.own_ancillaries
            ui.anc_slot, ui.anc_page, ui.overlay = 'all', 1, nil
        elseif id == 'anc_sort' then
            V.capture(); ui.anc_sort = ui.anc_sort == 'slot' and 'rarity' or 'slot'
            ui.anc_page, ui.overlay = 1, nil
        elseif id == 'anc_slots' then
            V.capture(); ui.overlay = ui.overlay ~= 'anc_slot' and 'anc_slot' or nil
        elseif substring(id, 1, 11) == 'anc_rarity_' then
            V.capture(); ui.anc_rarity = substring(id, 12)
            ui.anc_page, ui.overlay = 1, nil
        elseif substring(id, 1, 8) == 'ancslot_' then
            V.capture(); ui.anc_slot = substring(id, 9)
            ui.anc_page, ui.overlay = 1, nil
        elseif substring(id, 1, 7) == 'anc_do_' then
            V.capture()
            if ctx.ancillaries and ctx.ancillaries() then
                ctx.ancillaries().grant(tonumber(substring(id, 8)))
                return
            end
        elseif id == 'capply_auto_upgrade' then
            V.capture()
            ctx.command('auto_upgrade_reserve', cmd_draft.auto_upgrade)
            return
        elseif id == 'crevert_auto_upgrade' then
            V.capture()
            local up = ctx.auto_upgrade()
            if up then
                cmd_draft.auto_upgrade = tostring(up.reserve())
                cm:clear_saved_value(ctx.setting('auto_upgrade', 'profile_input'))
                V.sync_cmd_input('auto_upgrade')
            end
        elseif id == 'skill_template' then
            V.capture()
            local e, err = ctx.auto_skills().editor(M.selected_cqi)
            if e then
                e.page, e.character_name, e.cqi = 1, selected_name(), M.selected_cqi
                skill_editor, ui.overlay = e, 'skill_template'
            else
                ctx.message(err, true)
            end
        elseif substring(id, 1, 6) == 'route_' then
            local e = skill_editor
            if ui.overlay ~= 'skill_template' or not e then return end
            local pick = tonumber(id:match('^route_pick_(%d+)$'))
            local remove = tonumber(id:match('^route_remove_(%d+)$'))
            if pick and e.options[pick] and #e.keys < 3 then
                for _, chosen in ipairs(e.keys) do if chosen == e.options[pick] then return end end
                e.keys[#e.keys + 1] = e.options[pick]
            elseif remove and e.keys[remove] then table.remove(e.keys, remove)
            elseif id == 'route_clear' then e.keys = {}
            elseif id == 'route_policy' then e.policy = e.policy == 'wait' and 'skip' or 'wait'
            elseif id == 'route_prev' then e.page = e.page - 1
            elseif id == 'route_next' then e.page = e.page + 1
            elseif id == 'route_cancel' then skill_editor, ui.overlay = nil, nil
            elseif id == 'route_save' then
                if e.cqi ~= M.selected_cqi then
                    ctx.message('当前选中角色已变化，请取消并重新打开模板', true)
                else
                    local ok, msg = ctx.auto_skills().save_template(e.cqi, e)
                    ctx.message(msg, not ok)
                    if ok then skill_editor, ui.overlay = nil, nil end
                end
            end
        elseif id == 'income_open' then
            V.capture(); go_page('内政')
        elseif substring(id, 1, 12) == 'incomequick_' then
            V.capture(); ctx.apply('income', true, substring(id, 13)); return
        elseif substring(id, 1, 10) == 'presetval_' then
            V.capture()
            local idx_s, fid = string.match(id, '^presetval_(%d+)_(.+)$')
            local idx = tonumber(idx_s)
            local def = fid and definitions[fid]
            if def and def.presets and idx and def.presets[idx] then
                ctx.apply(fid, true, tostring(def.presets[idx])); return
            end
        elseif id == 'preset_apply' then
            local kind = ui.overlay == 'preset_campaign' and 'campaign' or ui.overlay == 'preset_battle' and 'battle'
            ui.overlay = nil
            if kind then
                ctx.apply_preset(ctx.presets[kind], kind == 'campaign' and '战役发育预设' or '精锐战斗预设', offer_undo)
                return
            end
        elseif id == 'preset_cancel' then
            ui.overlay = nil
        elseif substring(id, 1, 4) == 'tab_' then
            V.capture()
            local was_collapsed = ui.collapsed
            go_page(substring(id, 5))
            ui.collapsed = false
            if was_collapsed then create_ui(); return end
        elseif id == 'cmd_preset_campaign' or id == 'cmd_preset_battle' then
            V.capture()
            ui.overlay = id == 'cmd_preset_campaign' and 'preset_campaign' or 'preset_battle'
        elseif substring(id, 1, 4) == 'cmd_' then
            V.capture()
            local key = substring(id, 5)
            if key == 'auto_upgrade' then
                local up = ctx.auto_upgrade()
                if up and up.enabled() and tonumber(cmd_draft.auto_upgrade) ~= up.reserve() then
                    ctx.message('留存底线已修改：点「应用」生效，或「还原」放弃')
                else
                    ctx.command(key, cmd_draft[key])
                    return
                end
            else
                ctx.command(key, cmd_draft[key])
                return
            end
        elseif substring(id, 1, 6) == 'cplus_' or substring(id, 1, 7) == 'cminus_' then
            V.capture()
            local is_minus = substring(id, 1, 7) == 'cminus_'
            local key = substring(id, is_minus and 8 or 7)
            local cmd = command_defs[key]
            if not cmd then return end
            local n = ctx.validate(cmd, cmd_draft[key])
            n = math.max(cmd.min or cmd.step, math.min(cmd.max, n + (is_minus and -cmd.step or cmd.step)))
            cmd_draft[key] = tostring(n)
            for _, row in ipairs(current_rows) do
                if row.is_cmd and row.def.id == key and row.input then row.input:SetStateText(cmd_draft[key]) end
            end
        else
            local action, key = string.match(id, '^([^_]+)_(.+)$')
            local def = definitions[key]
            if action == 'fav' and (def or command_defs[key]) then
                V.capture()
                favourites[key] = not favourites[key]
                cm:set_saved_value(ctx.setting(key, 'favourite'), favourites[key])
            elseif not def then
                return
            elseif action == 'plus' or action == 'minus' or action == 'choice' then
                V.capture()
                local n = ctx.validate(def, draft[key])
                local low = def.min or (def.choices and 1 or 0)
                n = math.max(low, math.min(def.max, n + (action == 'minus' and -def.step or def.step)))
                if action == 'choice' and n == tonumber(draft[key]) then n = 1 end
                draft[key] = tostring(n)
                for _, row in ipairs(current_rows) do if row.def.id == key and row.input then row.input:SetStateText(draft[key]) end end
            elseif action == 'toggle' then
                V.capture()
                local on, actual = ctx.read(def)
                -- A typed value the player has not applied yet is not thrown away by
                -- the state button: it shows the 应用 / 还原 line instead.
                if on and not def.toggle and not draft_matches(draft[key], actual) then
                    ctx.message('数值已修改：点「应用」生效，或「还原」放弃')
                else
                    ctx.apply(key, not on, draft[key])
                    return
                end
            elseif action == 'apply' then
                V.capture()
                ctx.apply(key, true, draft[key])
                return
            elseif action == 'revert' then
                V.capture()
                local on, actual = ctx.read(def)
                if on then
                    draft[key] = tostring(actual)
                    cm:clear_saved_value(ctx.setting(key, 'profile_input'))
                    V.sync_input(key)
                end
            end
        end
        render(substring(id, 1, 4) == 'tab_' or id == 'favourites_only' or id == 'sheet_close')
    end

    -- A new player faction gets a fresh UI state; saved drafts are the model's.
    function V.reset()
        ui.spawn=nil
        faction_view.reset()
        cached_items, row_states = nil, nil
        skill_editor = nil
        ui.buff_page, ui.buff_group = 1, '全部'
        ui.strategic_page, ui.anc_page = 1, 1
        ui.query, ui.search_text, ui.search_open, ui.only_favourites = '', '', false, false
        ui.home_resource_page, ui.own_regiments, ui.own_ancillaries = 1, true, true
        ui.anc_rarity, ui.anc_slot, ui.anc_sort = 'all', 'all', 'rarity'
        ui.strategic_category, ui.overlay, ui.sheet, ui.armed, ui.undo = 'all', nil, false, nil, nil
        strategic_inputs, strategic_draft, current_rows, search = {}, {}, {}, nil
        for index, def in ipairs(STRATEGIC.resources) do
            strategic_draft['resource_' .. index] = cm:get_saved_value(ctx.setting('resource_' .. def.id, 'target'))
        end
        if panel and root_key(core:get_ui_root()) ~= ui_root then create_ui() else close_list() end
    end

    function V.layout_info()
        local S, TS = K.scale()
        return {scale = S, text_scale = TS, auto = K.info.auto, clamped = K.info.clamped,
            probe_w = K.info.probe_w, res_w = K.info.res_w, root_w = K.info.root_w, panel_h = K.PANEL_H}
    end

    function V.launcher() return launcher end
    function V.panel() return panel end
    function V.left_home(u, name)
        if not u or root_key(core:get_ui_root()) ~= ui_root then return false end
        return left_home(u, name)
    end
    function V.store_point(u, name)
        if u and root_key(core:get_ui_root()) == ui_root then store_point(u, name) end
    end
    return V
end
