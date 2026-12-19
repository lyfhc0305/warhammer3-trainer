-- Category tabs in the native elite recruitment window, whose single row of cards
-- gets long once foreign regiments join it. The window and its cards belong to the
-- game and are rebuilt at will, so nothing here keeps a UIComponent between calls:
-- pcall cannot catch a stale C++ pointer.
local function create_elite_tabs(env)
    local MARK, HOLDER = env.prefix .. 'filter_hidden', env.prefix .. 'elite_tabs'
    -- Keep the game's long category names in tooltips and use short tabs.
    local SHORT = {
        infantry='步兵', missile_infantry='远程步兵', cavalry_chariots='骑兵战车',
        missile_cavalry_chariots='远程骑兵', monster_beasts='怪兽野兽', flying_war_machine='飞行器械',
        missile_monster_beasts='远程怪兽', artillery_war_machines='炮兵器械',
    }
    local api = {}
    local page,layout=1,nil
    local defs, selected, drawn = {}, 'all', nil
    function api.update()
        defs = {}
        for _, def in ipairs(env.units) do
            defs[def.id] = def
            defs[def.native_key] = def
        end
    end
    api.update()

    local function child(parent, name)
        local found = parent:Find(name, false)
        return found and UIComponent(found) or nil
    end

    local function category_of(card)
        local def = defs[card.key]
        return def and def.category or 'other'
    end

    -- Cards hidden here are marked ON the card, so one the game hid stays hidden.
    function api.reveal(cards)
        for _, card in ipairs(cards) do
            local marker = child(card.node, MARK)
            if marker and marker:GetStateText() == 'hidden' then
                marker:SetStateText('')
                card.node:SetVisible(true)
            end
        end
    end

    local function tabs_for(cards)
        local tabs, seen, known = {}, {}, 0
        for _, card in ipairs(cards) do
            local id, def = category_of(card), defs[card.key]
            if not seen[id] then
                seen[id] = {id=id, count=0, order=def and def.category_order or 999,
                    label=def and (SHORT[id] or def.category_label) or '其他',
                    title=def and def.category_label or '其他'}
                tabs[#tabs + 1] = seen[id]
                if def then known = known + 1 end
            end
            seen[id].count = seen[id].count + 1
        end
        table.sort(tabs, function(a, b) return a.order == b.order and a.id < b.id or a.order < b.order end)
        return tabs, seen, known
    end

    -- The row sits in the free band between the window title and the frame of the list.
    local function draw(list, view, tabs, total)
        local x, y = view:Position()
        local width = view:Dimensions()
        local gap, height = env.px(4), env.px(24)
        local rows = {{id='all', label='全部', title='全部精英', count=total}}
        for _, tab in ipairs(tabs) do rows[#rows + 1] = tab end
        local tab_w = math.min(env.px(96), math.floor((width - gap * (#rows + 1)) / #rows))
        local span = tab_w * #rows
        -- With expanded rosters and the paid tab, equal widths can truncate
        -- all three ranged labels to the same prefix. Share room by glyph count.
        if tab_w < env.px(60) then
            local wanted = 0
            for _, row in ipairs(rows) do
                local chars = env.chars(row.label)
                row.width = env.px(8 + 12 * (chars and #chars or 4))
                wanted = wanted + row.width
            end
            gap = math.max(1, math.min(gap, math.floor((width - wanted) / (#rows + 1))))
            local available = width - gap * (#rows + 1)
            span = 0
            for _, row in ipairs(rows) do
                row.width = math.max(1, math.floor(available * row.width / wanted))
                span = span + row.width
            end
        end
        local left = x + math.floor((width - span - gap * (#rows - 1)) / 2)
        local top = y - height - gap
        local signature = {selected, width, left, top, gap, height}
        for _, row in ipairs(rows) do signature[#signature + 1] = row.id .. row.count end
        signature = table.concat(signature, ',')
        local holder = child(list, HOLDER)
        if holder and drawn == signature then return end
        if holder then holder:Destroy() end
        drawn = signature
        holder = env.make(list, 'elite_tabs', 'ui/wh3pt/label', nil, left, top, width, height)
        for _, row in ipairs(rows) do
            local w = row.width or tab_w
            local tab = env.make(holder, 'elite_tab_' .. row.id, 'ui/wh3pt/button', 'button',
                left, top, w, height, row.label,
                row.id == selected and 'selected' or 'active')
            tab:SetTooltipText(row.title .. ' · ' .. row.count .. ' 支', true)
            left = left + w + gap
        end
    end

    -- A separate paid page for units without a usable native group. The
    -- holder is a sibling of the native list: never insert fake engine cards.
    local function dynamic_page(list,view,units)
        if not list then return end
        local old=child(list,env.prefix..'dynamic_list')
        if not view or selected~='dynamic' or #units==0 then
            if old then old:Destroy() end
            layout=nil
            return
        end
        local px=env.px
        local x,y=view:Position()
        local w,h=view:Dimensions()
        local gap,foot=px(5),px(30)
        local slots=math.max(1,math.floor((w-gap)/(px(116)+gap)))
        local pages=math.ceil(#units/slots)
        page=math.min(pages,math.max(1,page))
        local first=(page-1)*slots+1
        local notice=env.model.dynamic_message or '按基础费用招募至选中领主，不消耗原池库存'
        local sig={x,y,w,h,page,pages,notice,tostring(env.model.busy)}
        for i=first,math.min(first+slots-1,#units) do
            local def=units[i]
            sig[#sig+1]=def.id..':'..(def.price_notice or def.recruitment_cost)
        end
        local signature=table.concat(sig,'|')
        if old and layout==signature then return end
        if old then old:Destroy() end
        layout=nil
        local holder=env.make(list,'dynamic_list','ui/wh3pt/label',nil,x,y,w,h)
        local function create(id,kind,l,t,width,height,text,state)
            return env.make(holder,id,'ui/wh3pt/'..kind,kind=='button' and 'button' or nil,
                l,t,width,height,text,state or 'active')
        end
        local width=math.floor((w-gap*(slots+1))/slots)
        local icon_h=math.max(px(20),math.min(h-foot-px(72),px(106)))
        for i=first,math.min(first+slots-1,#units) do
            local def=units[i]
            local l=x+gap+(i-first)*(width+gap)
            local tip=def.label..' · '..def.id..'\n'..def.dynamic..'\n'..
                (def.price_hint or ('基础招募费 '..def.recruitment_cost..' 金'))..' · 维护费 '..def.upkeep_cost
            create('dynamic_card_'..i,'card',l,y+gap,width,h-foot-gap*2):SetTooltipText(tip,true)
            if def.icon then
                local iw=math.floor(icon_h/2)
                local icon=create('dynamic_icon_'..i,'icon',l+math.floor((width-iw)/2),y+gap*2,iw,icon_h,'')
                icon:SetImagePath(def.icon,0,false)
                icon:SetTooltipText(tip,true)
            end
            env.make(holder,'dynamic_name_'..i,'ui/wh3pt/label','label',l+gap,y+h-foot-px(59),width-2*gap,px(24),
                def.label,'quiet_center'):SetTooltipText(tip,true)
            if def.price_hint then
                env.make(holder,'dynamic_hint_'..i,'ui/wh3pt/label','label',l+gap,y+h-foot-px(33),
                    width-2*gap,px(25),def.price_notice,'quiet_center'):SetTooltipText(tip,true)
            else
                create('mod_buy_'..def.id,'button',l+gap,y+h-foot-px(33),width-2*gap,px(25),
                    env.model.busy and '请稍候' or '招募 '..def.recruitment_cost..' 金'):SetTooltipText(tip,true)
            end
        end
        local pad=pages>1 and px(74) or gap
        if pages>1 then
            create('dynamic_prev','button',x+gap,y+h-foot,px(64),px(24),'上一页')
            create('dynamic_next','button',x+w-px(64)-gap,y+h-foot,px(64),px(24),'下一页')
            notice=page..'/'..pages..' · '..notice
        end
        env.make(holder,'dynamic_note','ui/wh3pt/label','label',x+pad,y+h-foot,w-2*pad,px(24),notice,'quiet_center')
        layout=signature
    end
    local function clear(list)
        selected, drawn = 'all', nil
        local holder = list and child(list, HOLDER)
        if holder then holder:Destroy() end
    end

    -- Runs after the duplicates are gone, so a tab counts what can really be recruited.
    function api.apply(list, view, boxes, cards, enabled)
        local showing = {}
        for _, card in ipairs(cards) do
            if card.node:Visible(false) then showing[#showing + 1] = card end
        end
        local tabs, seen, known = tabs_for(showing)
        local extra={}
        if enabled and list and view then
            local visible={}
            for _,card in ipairs(showing) do visible[card.key]=true end
            for _,def in ipairs(env.dynamic()) do
                if def.dynamic and not visible[def.id] then extra[#extra+1]=def end
            end
        end
        if #extra>0 then
            tabs[#tabs+1]={id='dynamic',label='动态招募',title='Mod 动态招募',count=#extra}
            seen.dynamic=true
        end
        if enabled and list and view and (known>=2 or #extra>0) then
            if not seen[selected] then selected = 'all' end
            draw(list, view, tabs, #showing)
            for _, card in ipairs(showing) do
                if selected ~= 'all' and category_of(card) ~= selected then
                    local marker = child(card.node, MARK)
                    if not marker then
                        marker = UIComponent(card.node:CreateComponent(MARK, 'ui/wh3pt/label'))
                        marker:SetVisible(false)
                    end
                    marker:SetStateText('hidden')
                    card.node:SetVisible(false)
                end
            end
        else
            clear(list)
        end
        dynamic_page(list,view,extra)
        for _, box in ipairs(boxes) do
            if box.Layout then pcall(function() box:Layout() end) end
        end
    end

    function api.select(id)
        if selected~=id then page=1; env.model.dynamic_message=nil end
        selected=id
    end
    function api.move(delta) page=page+delta end
    function api.selected() return selected end
    return api
end
