-- Strategic campaign map teleportation using native spawn-location queries and read-back.
local function create_teleport(env)
    local api, pending, generation = {}, false, 0
    local armed_cqi, armed_owner = nil, nil
    local trace = env.journal and env.journal('wh3pt_teleport.log', 512 * 1024)
    local function note(text)
        (ModLog or out)('[WH3PT teleport] ' .. text)
        if trace then trace(text) end
    end
    local function lookup_str(cqi)
        return cm.char_lookup_str and cm:char_lookup_str(cqi) or ('character_cqi:' .. tostring(cqi))
    end
    local function valid_mover(ch, owner)
        if not ch or (ch.is_null_interface and ch:is_null_interface()) then return false end
        if not ch.faction or ch:faction():is_null_interface() or ch:faction():name() ~= owner then return false end
        if ch.is_wounded and ch:is_wounded() then return false end
        if ch.has_military_force and ch:has_military_force() then
            local force = ch:military_force()
            if force and not force:is_null_interface() and force.is_armed_citizenry and force:is_armed_citizenry() then
                return false
            end
        end
        return true
    end
    local function valid_xy(x, y)
        return type(x) == 'number' and type(y) == 'number' and x >= 0 and y >= 0
    end
    local function execute_teleport(mover, owner, x, y, label_desc)
        local cqi = mover:cqi()
        if env.reselect then env.reselect(cqi) end
        assert(cm.teleport_to, '当前战役环境不支持战略传送接口')
        assert(valid_xy(x, y), '目标附近没有可用的通行落点，请换个位置重试')
        x, y = math.floor(x + 0.5), math.floor(y + 0.5)
        local before_x = mover.logical_position_x and mover:logical_position_x() or nil
        local before_y = mover.logical_position_y and mover:logical_position_y() or nil
        if before_x == x and before_y == y then
            env.message('选中角色已在目标落点 (' .. tostring(x) .. ', ' .. tostring(y) .. ')')
            return
        end
        note('teleport character ' .. tostring(cqi) .. ' (' .. tostring(before_x) .. ',' .. tostring(before_y)
            .. ') -> (' .. tostring(x) .. ',' .. tostring(y) .. ') [' .. label_desc .. ']')
        cm:teleport_to(lookup_str(cqi), x, y)
        local token = generation
        pending = true
        env.callback(function()
            if token ~= generation then return end
            pending = false
            env.guard(function()
                local mover_now = cm.get_character_by_cqi and cm:get_character_by_cqi(cqi) or mover
                assert(valid_mover(mover_now, owner), '传送目标角色已失效')
                if env.reselect then env.reselect(cqi) end
                local after_x = mover_now.logical_position_x and mover_now:logical_position_x() or nil
                local after_y = mover_now.logical_position_y and mover_now:logical_position_y() or nil
                note('readback character ' .. tostring(cqi) .. ': (' .. tostring(after_x) .. ',' .. tostring(after_y) .. ')')
                if after_x ~= x or after_y ~= y then
                    error('传送未生效（当前角色可能处于围城或锁定姿态，请先解除围城或切回普通姿态）')
                end
                env.message('已传送至' .. label_desc .. ' (' .. tostring(after_x) .. ', ' .. tostring(after_y) .. ')')
            end)
            env.render()
        end, 0.1)
    end

    function api.enabled()
        local ok, f = pcall(env.faction)
        if not ok or not armed_cqi or f:name() ~= armed_owner then return false end
        return true
    end
    function api.armed_cqi() return armed_cqi end
    function api.reset()
        pending, armed_cqi, armed_owner = false, nil, nil
        generation = generation + 1
    end
    function api.toggle(value)
        local f = env.faction()
        local want = value == nil and (armed_cqi == nil) or value == true
        if not want then
            local was = armed_cqi ~= nil
            armed_cqi, armed_owner = nil, nil
            if value == nil and was then env.message('已取消点选传送') end
            return false
        end
        assert(not pending, '请等待上次传送回读完成')
        assert(cm:is_local_players_turn(true), '请在己方回合使用战略传送')
        local ch = env.character and env.character()
        assert(valid_mover(ch, f:name()), '请先选中我方在役领主或英雄，再开启点选传送')
        armed_cqi, armed_owner = ch:cqi(), f:name()
        note('armed character ' .. tostring(armed_cqi) .. ' for ' .. armed_owner)
        env.message('点选传送已就绪：请点击地图上的目标城镇或军队（再点开关取消）')
        return true
    end
    function api.to_camera()
        assert(not pending, '请等待上次传送回读完成')
        local f = env.faction()
        local owner = f:name()
        assert(cm:is_local_players_turn(true), '请在己方回合使用战略传送')
        local ch = (armed_cqi and armed_owner == owner and cm:get_character_by_cqi(armed_cqi))
            or (env.character and env.character())
        assert(valid_mover(ch, owner), '请先选中我方在役领主或英雄，再执行镜头传送')
        assert(cm.get_camera_position and cm.dis_to_log
            and cm.find_valid_spawn_location_for_character_from_position, '当前战役环境不支持镜头传送接口')
        local cx, cy = cm:get_camera_position()
        assert(type(cx) == 'number' and type(cy) == 'number', '无法读取当前战略镜头位置')
        local lx, ly = cm:dis_to_log(cx, cy)
        assert(type(lx) == 'number' and type(ly) == 'number', '无法转换镜头逻辑坐标')
        lx, ly = math.floor(lx + 0.5), math.floor(ly + 0.5)
        local x, y = cm:find_valid_spawn_location_for_character_from_position(owner, lx, ly, true, 5)
        if not valid_xy(x, y) then
            x, y = cm:find_valid_spawn_location_for_character_from_position(owner, lx, ly, false, 12)
        end
        if not valid_xy(x, y) then
            x, y = cm:find_valid_spawn_location_for_character_from_position(owner, lx, ly, false, 24)
        end
        armed_cqi, armed_owner = nil, nil
        execute_teleport(ch, owner, x, y, '镜头中心')
    end

    core:remove_listener('wh3pt_teleport_settlement')
    core:add_listener('wh3pt_teleport_settlement', 'SettlementSelected', function()
        return armed_cqi ~= nil
    end, function(c)
        if cm:is_multiplayer() or pending or not armed_cqi then return end
        env.guard(function()
            local f = env.faction()
            local owner = f:name()
            if owner ~= armed_owner or not cm:is_local_players_turn(true) then
                armed_cqi, armed_owner = nil, nil
                env.render()
                return
            end
            local mover = cm:get_character_by_cqi(armed_cqi)
            armed_cqi, armed_owner = nil, nil
            assert(valid_mover(mover, owner), '待传送角色已失效，点选传送已取消')
            if env.reselect then env.reselect(mover:cqi()) end
            local region_name
            if c and c.garrison_residence then
                local gr = c:garrison_residence()
                local reg = gr and (not gr.is_null_interface or not gr:is_null_interface()) and gr.region and gr:region()
                if reg and (not reg.is_null_interface or not reg:is_null_interface()) then region_name = reg:name() end
            end
            if (not region_name or region_name == '') and c and c.settlement then
                local st = c:settlement()
                local reg = st and (not st.is_null_interface or not st:is_null_interface()) and st.region and st:region()
                if reg and (not reg.is_null_interface or not reg:is_null_interface()) then region_name = reg:name() end
            end
            assert(type(region_name) == 'string' and region_name ~= '', '无法读取目标城镇所在区域')
            assert(cm.find_valid_spawn_location_for_character_from_settlement, '当前战役环境不支持城镇落点查找接口')
            local sea = mover.is_at_sea and mover:is_at_sea() or false
            local x, y = cm:find_valid_spawn_location_for_character_from_settlement(owner, region_name, sea, true, 5)
            if not valid_xy(x, y) then
                x, y = cm:find_valid_spawn_location_for_character_from_settlement(owner, region_name, sea, false, 12)
            end
            if not valid_xy(x, y) and sea then
                x, y = cm:find_valid_spawn_location_for_character_from_settlement(owner, region_name, false, false, 12)
            end
            execute_teleport(mover, owner, x, y, '目标城镇旁')
        end)
        env.render()
    end, true)

    core:remove_listener('wh3pt_teleport_character')
    core:add_listener('wh3pt_teleport_character', 'CharacterSelected', function(c)
        return armed_cqi ~= nil and c and c.character ~= nil
    end, function(c)
        if cm:is_multiplayer() or pending or not armed_cqi then return end
        env.guard(function()
            local target_ch = c:character()
            if not target_ch or (target_ch.is_null_interface and target_ch:is_null_interface()) then return end
            if target_ch:cqi() == armed_cqi then return end
            local f = env.faction()
            local owner = f:name()
            if owner ~= armed_owner or not cm:is_local_players_turn(true) then
                armed_cqi, armed_owner = nil, nil
                env.render()
                return
            end
            local mover = cm:get_character_by_cqi(armed_cqi)
            armed_cqi, armed_owner = nil, nil
            assert(valid_mover(mover, owner), '待传送角色已失效，点选传送已取消')
            if env.reselect then env.reselect(mover:cqi()) end
            local target_lookup = lookup_str(target_ch:cqi())
            local x, y = -1, -1
            if cm.find_valid_spawn_location_for_character_from_character then
                x, y = cm:find_valid_spawn_location_for_character_from_character(owner, target_lookup, true, 4)
                if not valid_xy(x, y) then
                    x, y = cm:find_valid_spawn_location_for_character_from_character(owner, target_lookup, false, 9)
                end
            end
            if not valid_xy(x, y) and cm.find_valid_spawn_location_for_character_from_position
                and target_ch.logical_position_x and target_ch.logical_position_y then
                x, y = cm:find_valid_spawn_location_for_character_from_position(
                    owner, target_ch:logical_position_x(), target_ch:logical_position_y(), false, 12)
            end
            execute_teleport(mover, owner, x, y, '目标角色旁')
        end)
        env.render()
    end, true)

    api.reset()
    return api
end
