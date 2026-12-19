-- Uses the native scroll container and the same measured text styles as the
-- rest of the trainer. An edit belongs to a faction and (when relevant) target.
local function create_faction_view(ctx, list)
    local K = ctx.kit
    local X, W, CW, TOP = K.CX, K.ROW_W, K.CW, 132
    local label, button, card, input = K.label, K.button, K.card, K.input
    local filters = {'全部', '资源', '机制', '加成', '已开'}
    local page, expanded, fields, drafts, routes = 1, false, {}, {}, {}
    local api = {}
    function api.detach() fields, routes = {}, {} end
    function api.reset()
        api.detach()
        page, expanded, drafts = 1, false, {}
    end
    function api.capture()
        for key, field in pairs(fields) do
            local text = field.widget:GetStateText()
            if text ~= field.initial then drafts[key] = text end
        end
    end
    function api.click(id)
        local run = routes[id]
        if run then run() end
    end
    local function act(parent, id, x, y, w, h, text, style, enabled, tip)
        local u = button(parent, 'fac_' .. id, x, y, w, h, text, style)
        if tip then K.tooltip(u, tip) end
        u:SetDisabled(not enabled)
        if not enabled then routes['fac_' .. id] = nil end
        return u
    end
    local function full_hint(parent, id, y, w, text, style, tip)
        local u = label(parent, 'fac_' .. id, X+10, y, w, 24, text, style)
        if tip then K.tooltip(u, tip) end
    end
    local function resource(parent, y, row, text, ready)
        local def, key = row.def, 'r' .. row.index
        local tip = def.label .. ' · 可输入 ' .. row.min .. '～' .. row.max
        if def.kind == 'sigils' then tip = tip .. '\n只设置剩余点数，保留已强化的符印。'
        elseif not def.kind and not def.loss then tip = tip .. '\n此资源只能增加。'
        elseif not def.kind and not def.gain then tip = tip .. '\n此资源只能扣减。' end
        card(parent, 'fac_card_' .. key, X, y, W, 68, '', row.floor and 'enabled' or 'active')
        local inset = 10
        if def.icon and def.icon ~= '' then
            local icon = K.icon(parent, 'fac_icon_' .. key, X+9, y+4, 24, 24)
            icon:SetImagePath(def.icon, 0, false)
            K.tooltip(icon, tip)
            inset = 40
        end
        K.tooltip(label(parent, 'fac_name_' .. key, X+inset, y+4, W-inset-152, 24, def.label, 'body'), tip)
        label(parent, 'fac_value_' .. key, X+W-150, y+4, 140, 24, '当前 ' .. list.number(row.value), 'accent_right')
        full_hint(parent, 'target_' .. key, y+35, 40, '目标', 'quiet')
        local field = input(parent, 'fac_input_' .. key, X+50, y+33, 108, 28, text)
        K.tooltip(field, tip)
        act(parent, 'set_' .. key, X+164, y+33, 62, 28, '设置', 'accent', ready, '立即设置一次，关闭开关不会撤回。')
        if def.floor then
            local tip_floor = '使用左侧目标数。仅在己方回合开始时补足差额，超过目标时不扣减。'
            act(parent, 'floor_' .. key, X+234, y+33, W-243, 28, row.floor and ('关闭保底 ' .. row.floor) or '开启回合保底',
                row.floor and 'enabled' or 'chip', ready and (row.floor or row.max > 0), tip_floor)
        else
            local range = row.max >= 2147483647 and '仅本次设置' or (row.min .. '～' .. row.max)
            if not def.kind and not def.loss then range = '只能增加' end
            label(parent, 'fac_limit_' .. key, X+230, y+34, W-240, 26, range, 'quiet_right')
        end
        return field
    end
    local function action(parent, y, row, text, ready)
        local id, field = row.id, nil
        local w = row.default and W-228 or W-120
        card(parent, 'fac_card_' .. id, X, y, W, 54, '', row.on and 'enabled' or 'active')
        full_hint(parent, 'name_' .. id, y+3, w, row.label, 'body', row.tip)
        full_hint(parent, 'hint_' .. id, y+27, w, row.hint, 'hint', row.hint .. (row.tip and '\n' .. row.tip or ''))
        if row.default then
            field = input(parent, 'fac_input_' .. id, X+W-210, y+13, 102, 28, text)
            K.tooltip(field, '输入目标值 0～' .. row.max)
        end
        act(parent, 'do_' .. id, X+W-100, y+12, 90, 30, row.button, row.on and 'enabled' or 'chip',
            ready and row.enabled, row.tip or row.hint)
        return field
    end
    local function perk(parent, y, row, text, ready)
        local def, id, on = row.def, 'p' .. row.index, row.value
        local sign = def.effects[1].multiplier < 0 and '−' or '+'
        local fixed = def.max == 1
        local width = fixed and W-128 or W-220
        local verb = def.effects[1].multiplier < 0 and '减少' or '增加'
        local hint = on and ('已开  ' .. sign .. on .. def.unit) or (verb .. ' 1～' .. def.max .. def.unit)
        local tip = def.label .. ' · 输入 1～' .. def.max .. '，应用后持续生效。'
        if def.count then
            hint = '后续施放 · ' .. def.count .. ' 项仪式'
            tip = def.label .. '\n减少后续施放的独立冷却。已有倒计时、共享冷却、费用和解锁条件仍遵循原版。'
        elseif fixed then
            hint, tip = '额外 ' .. def.default .. def.unit, def.label .. ' · 开启后持续生效'
        end
        card(parent, 'fac_card_' .. id, X, y, W, 54, '', on and 'enabled' or 'active')
        full_hint(parent, 'name_' .. id, y+3, width, def.label, 'body', tip)
        full_hint(parent, 'hint_' .. id, y+27, width, hint, 'hint', tip)
        if fixed then
            act(parent, 'toggle_' .. id, X+W-100, y+12, 90, 30, on and '已开 · 关' or '开启',
                on and 'enabled' or 'chip', ready, tip)
        else
            local field = input(parent, 'fac_input_' .. id, X+W-206, y+13, 68, 28, text)
            K.tooltip(field, tip)
            act(parent, 'apply_' .. id, X+W-132, y+12, 62, 30, '应用', 'accent', ready, tip)
            act(parent, 'off_' .. id, X+W-64, y+12, 54, 30, '关闭', 'ghost_card', ready and on ~= nil)
            return field
        end
    end
    function api.draw(parent)
        local service = ctx.faction_actions()
        local info = service.model()
        local ready, blocks, h = info.ready, {}, 0
        local function add(id, height, sig, draw, field, initial)
            blocks[#blocks+1] = {id='fac_' .. id, height=height, sig=sig, y=TOP+h, draw=draw, field=field, initial=initial}
            h = h + height + 4
        end
        local function section(id, title, hint)
            add(id, 27, title .. hint, function(p, y) list.section(p, 'fac_' .. id, y, title, hint, W) end)
        end
        local function bind(id, enabled, fn)
            if enabled then routes['fac_' .. id] = fn end
        end
        local function add_action(row)
            local key = row.id .. '_' .. tostring(row.expected)
            local initial = drafts[key] or tostring(row.default or '')
            local sig = table.concat({initial, row.label, row.hint, row.button, tostring(row.enabled), key,
                tostring(ready), tostring(row.max), tostring(row.on)}, '|')
            add(row.id, 54, sig, function(p,y) return action(p, y, row, initial, ready) end, key, initial)
            bind('do_' .. row.id, ready and row.enabled, function()
                if row.command then
                    ctx.command(row.command)
                else
                    local v = drafts[key] or initial
                    drafts[key], fields[key] = nil, nil
                    service.act(row.id, v, row.expected)
                end
            end)
        end
        local mortarch = ctx.mortarchs()
        if mortarch and mortarch.supported() then
            for _, id in ipairs({'mortarchs', 'mortarch_buildings'}) do
                local cmd = ctx.command_defs[id]
                local on = cmd.toggle and mortarch.enabled()
                if cmd.toggle or mortarch.buildings_supported() then
                    info.actions[#info.actions+1] = {id=id, command=id, label=cmd.label, hint=cmd.hint, enabled=true,
                        button=cmd.toggle and (on and '已开 · 关' or '开启') or cmd.btn, on=on}
                end
            end
        end
        if page == 1 or page == 2 or page == 5 then
            local count = 0
            for _, row in ipairs(info.resources) do
                if page ~= 5 or row.floor then
                    if count == 0 then section('resources', '专属资源', '保底只补差额') end
                    count = count+1
                    local key = 'r' .. row.index
                    local initial = drafts[key] or tostring(row.floor or row.value)
                    local sig = table.concat({initial, tostring(row.floor), row.value, row.max, tostring(ready)}, '|')
                    add(key, 68, sig, function(p,y) return resource(p, y, row, initial, ready) end, key, initial)
                    bind('set_' .. key, ready, function()
                        local v = drafts[key] or initial
                        drafts[key], fields[key] = nil, nil
                        service.set(row.index, v)
                    end)
                    bind('floor_' .. key, ready and row.def.floor and (row.floor or row.max > 0), function()
                        local v = drafts[key] or initial
                        drafts[key], fields[key] = nil, nil
                        if row.floor then service.floor(row.index, false)
                        else service.floor(row.index, v) end
                    end)
                end
            end
        end
        if page == 1 or page == 3 then
            if #info.chiefs > 0 then
                local recruited = 0
                for _, row in ipairs(info.chiefs) do if row.value then recruited = recruited+1 end end
                section('chiefs', '酋长效忠度', '已招募 ' .. recruited .. ' / ' .. #info.chiefs)
                add('chief_bar', 34, table.concat({info.chief_ready, tostring(ready), tostring(expanded), recruited}, '|'),
                    function(p,y)
                        act(p, 'expand', X, y+2, W-166, 30, expanded and '收起未招募酋长' or '查看未招募酋长',
                            'chip', recruited < #info.chiefs)
                        act(p, 'advance', X+W-160, y+2, 160, 30, '批量升一阶 · ' .. info.chief_ready, 'accent',
                            ready and info.chief_ready > 0, '每名符合条件的酋长提升一阶。最终任务战仍需亲自完成。')
                    end)
                bind('expand', recruited < #info.chiefs, function() expanded = not expanded end)
                bind('advance', ready and info.chief_ready > 0, function() service.act('chiefs') end)
                for _, row in ipairs(info.chiefs) do
                    if row.value or expanded then
                        row.expected = row.target
                        row.tip = '按原版进度升阶 · ' .. row.def.second .. ' / ' .. row.def.third .. '。保留最终任务战。'
                        add_action(row)
                    end
                end
            elseif info.chief_error then section('chiefs', '酋长效忠度', '暂时无法读取') end
            if #info.actions > 0 then
                section('actions', '专属机制', '按当前目标执行')
                for _, row in ipairs(info.actions) do add_action(row) end
            end
        end
        if page == 1 or page == 4 or page == 5 then
            local count = 0
            for _, row in ipairs(info.perks) do
                if page ~= 5 or row.value then
                    if count == 0 then section('perks', '持续加成', '当前玩家派系') end
                    count = count+1
                    local key = 'p' .. row.index
                    local initial = drafts[key] or tostring(row.value or row.def.default)
                    local sig = table.concat({initial, tostring(row.value), tostring(ready)}, '|')
                    add(key, 54, sig, function(p,y) return perk(p, y, row, initial, ready) end, key, initial)
                    if row.def.max == 1 then
                        bind('toggle_' .. key, ready, function() service.perk(row.index, not row.value and 1 or false) end)
                    else
                        bind('apply_' .. key, ready, function()
                            local v = drafts[key] or initial
                            drafts[key], fields[key] = nil, nil
                            service.perk(row.index, v)
                        end)
                        bind('off_' .. key, ready and row.value, function()
                            drafts[key], fields[key] = nil, nil
                            service.perk(row.index, false)
                        end)
                    end
                end
            end
        end
        if #blocks == 0 then
            add('empty', 60, tostring(page), function(p,y)
                local text = page == 5 and '尚未开启资源保底或持续加成' or '当前派系暂无此类项目'
                if info.key == 'wh3_prologue_kislev_expedition' then text = '序章未开放主战役的阵营机制' end
                label(p, 'fac_empty', X, y+10, W, 32, text, 'quiet_center')
            end)
        end
        list.open('faction_' .. info.key .. '_' .. page, h, TOP, nil, 58)
        local title = info.race_name ~= '' and (info.race_name .. ' · ' .. info.name) or info.name
        local header = label(parent, 'fac_identity', X, 58, CW-84, 30, title, 'section')
        K.tooltip(header, title .. '\n' .. info.key .. (ready and '' or '\n请等待己方回合或上次操作完成。'))
        act(parent, 'refresh', X+CW-74, 59, 74, 28, '刷新', 'chip', true, '重新读取阵营、选中目标与资源')
        bind('refresh', true, function()
            drafts, fields = {}, {}
            ctx.message('已刷新当前派系与选中目标')
        end)
        local width = math.floor((CW+4)/#filters)
        for i, text in ipairs(filters) do
            local id = 'filter_' .. i
            if i == 5 then text = text .. ' ' .. service.count() end
            act(parent, id, X+(i-1)*width, 94, width-4, 28, text, page == i and 'selected' or 'chip', true)
            bind(id, true, function() page = i end)
        end
        list.inside(function()
            for _, block in ipairs(blocks) do
                local field = list.row(block.id, block.y, block.height, block.sig, function(holder)
                    return block.draw(holder, block.y)
                end)
                if field then fields[block.field] = {widget=field, initial=block.initial} end
            end
        end)
    end
    return api
end
