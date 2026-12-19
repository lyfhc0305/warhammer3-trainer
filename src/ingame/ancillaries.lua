-- Cross-faction purple/crafted/rare ancillary dispenser with model read-back.
local function create_ancillaries(env)
    local api, pending, generation = {}, false, 0
    local use_cache = {}
    local literal_find = string.find_lua or string.find
    local trace = env.journal and env.journal('wh3pt_ancillaries.log', 512 * 1024)
    local function note(text)
        (ModLog or out)('[WH3PT ancillaries] ' .. text)
        if trace then trace(text) end
    end

    local SUBCULTURE_WORDS = {
        {'_emp_', 'empire'}, {'_dwf_', 'dwarfs'}, {'_hef_', 'high_elves'}, {'_def_', 'dark_elves'},
        {'_wef_', 'wood_elves'}, {'_lzd_', 'lizardmen'}, {'_skv_', 'skaven'}, {'_vmp_', 'vampire_counts'},
        {'_cst_', 'vampire_coast'}, {'_tmb_', 'tomb_kings'}, {'_grn_', 'greenskins'}, {'_brt_', 'bretonnia'},
        {'_chd_', 'chaos_dwarfs'}, {'_chs_', 'chaos'}, {'_cth_', 'cathay'}, {'_ksl_', 'kislev'},
        {'_ogr_', 'ogre_kingdoms'}, {'_nor_', 'norsca'}, {'_bst_', 'beastmen'}, {'_nag_', 'nagash'},
        {'_kho_', 'khorne'}, {'_tze_', 'tzeentch'}, {'_nur_', 'nurgle'}, {'_sla_', 'slaanesh'}, {'_dae_', 'daemons'},
    }

    local function set_busy(flag)
        pending = flag
        if env.set_busy then env.set_busy(flag) end
    end

    local function valid_character(ch, fname)
        if not ch or (ch.is_null_interface and ch:is_null_interface()) then return false end
        if not ch.faction or ch:faction():is_null_interface() or ch:faction():name() ~= fname then return false end
        if ch.is_wounded and ch:is_wounded() then return false end
        if ch.has_military_force and ch:has_military_force() then
            local mf = ch:military_force()
            if mf and (not mf.is_null_interface or not mf:is_null_interface())
                and mf.is_armed_citizenry and mf:is_armed_citizenry() then
                return false
            end
        end
        return true
    end

    local function character_label(ch)
        if env.character_name then
            local s = env.character_name(ch)
            if type(s) == 'string' and s ~= '' then return s end
        end
        if common and common.get_localised_string and ch.get_forename then
            local fore = common.get_localised_string(ch:get_forename()) or ''
            local sur = ch.get_surname and (common.get_localised_string(ch:get_surname()) or '') or ''
            local joined = (fore ~= '' and sur ~= '') and (fore .. '·' .. sur) or (fore ~= '' and fore or sur)
            if joined ~= '' then return joined end
        end
        return '当前角色'
    end

    local function item_label(def)
        if common and common.get_localised_string then
            local key = (def.mod_token and def.native_key) and ('ancillaries_onscreen_name_' .. def.native_key)
                or ('ancillaries_onscreen_name_' .. def.id)
            local ok, loc = pcall(common.get_localised_string, key)
            if ok and type(loc) == 'string' and loc ~= '' and loc ~= key
                and not literal_find(loc, '{{', 1, true)
                and not literal_find(loc, '[INVALID', 1, true) then
                return loc
            end
        end
        return def.label or def.id
    end

    function api.reset()
        use_cache = {}
        generation = generation + 1
        set_busy(false)
    end

    function api.grant_key(def, faction_name)
        if def.mod_token and not def.original then return def.native_key end
        local fname = faction_name or ''
        local sub = def.subcategory or (def.original and def.original.subcategory) or ''
        if (sub == 'character_rune' or sub == 'banner_rune' or sub == 'engineering_rune')
            and literal_find(fname, '_dwf_', 1, true) then
            return def.id
        end
        if sub == 'spell_fragment' and fname == 'wh3_main_tze_oracles_of_tzeentch' then
            return def.id
        end
        return def.native_key or def.id
    end

    function api.owned(def, f)
        if not f or not f.num_ancillaries_owned then return 0 end
        local total = f:num_ancillaries_owned(def.native_key or def.id) or 0
        if def.original and def.original.native_key then
            total = total + (f:num_ancillaries_owned(def.original.native_key) or 0)
        end
        if def.native_key and def.id ~= def.native_key then
            total = total + (f:num_ancillaries_owned(def.id) or 0)
        end
        return total
    end

    function api.can_faction_use(def, f)
        if not f or not def then return true end
        local fname = f:name()
        local bucket = use_cache[fname]
        if not bucket then
            bucket = {}
            use_cache[fname] = bucket
        end
        if bucket[def.id] ~= nil then return bucket[def.id] end

        if type(def.agent_races) == 'table' and #def.agent_races > 0 then
            local race_ok = false
            for _, tok in ipairs(def.agent_races) do
                if literal_find(fname, tok, 1, true) then
                    race_ok = true
                    break
                end
            end
            if not race_ok then
                bucket[def.id] = false
                return false
            end
        end

        if type(cco) == 'function' then
            local ok, res = pcall(function()
                local rec = cco('CcoAncillaryRecord', def.id)
                if rec and rec.Call then
                    return rec:Call('CanFactionUseAncillary(DatabaseRecordContext("CcoFactionRecord", "' .. fname .. '"))')
                end
                return nil
            end)
            if ok and type(res) == 'boolean' then
                bucket[def.id] = res
                return res
            end
        end

        local fset = def.faction_set or 'all'
        if fset == 'all' then
            bucket[def.id] = true
            return true
        end
        local matched = false
        for _, pair in ipairs(SUBCULTURE_WORDS) do
            if literal_find(fname, pair[1], 1, true) then
                if literal_find(fset, pair[2], 1, true) or literal_find(def.id, pair[1], 1, true) then
                    matched = true
                    break
                end
            end
        end
        bucket[def.id] = matched
        return matched
    end

    function api.grant(index)
        assert(not pending, '请等待上次发放回读完成')
        local f = env.faction()
        assert(cm:is_local_players_turn(true), '请在己方回合发放神器')
        local items = env.items or {}
        local def = items[index]
        assert(def, '未找到对应的神器条目')
        local fname = f:name()
        local key = api.grant_key(def, fname)
        local name = item_label(def)
        local ch = env.character and env.character()
        local use_char = valid_character(ch, fname) and cm.force_add_ancillary ~= nil
        local char_name = use_char and character_label(ch) or nil
        local before = f.num_ancillaries_owned and (f:num_ancillaries_owned(key) or 0) or nil

        if use_char then
            note('grant character ' .. tostring(ch:cqi()) .. ' ancillary ' .. key .. ' (before=' .. tostring(before) .. ')')
            cm:force_add_ancillary(ch, key, true, true)
        else
            assert(cm.add_ancillary_to_faction, '当前战役环境不支持派系装备发放接口')
            note('grant faction ' .. fname .. ' ancillary ' .. key .. ' (before=' .. tostring(before) .. ')')
            cm:add_ancillary_to_faction(f, key, true)
        end

        local token = generation
        set_busy(true)
        env.callback(function()
            if token ~= generation then return end
            local ok_f, f_now = pcall(env.faction)
            if not ok_f then
                set_busy(false)
                env.guard(function() error(f_now) end)
                env.render()
                return
            end
            local after = f_now.num_ancillaries_owned and (f_now:num_ancillaries_owned(key) or 0) or nil
            if use_char and before ~= nil and after <= before and cm.add_ancillary_to_faction then
                note('character equip rejected for ' .. key .. ', falling back to faction pool')
                local ok_fb, err_fb = pcall(function() cm:add_ancillary_to_faction(f_now, key, true) end)
                if ok_fb then
                    env.callback(function()
                        if token ~= generation then return end
                        set_busy(false)
                        env.guard(function()
                            local f_fb = env.faction()
                            local after_pool = f_fb.num_ancillaries_owned and (f_fb:num_ancillaries_owned(key) or 0) or nil
                            note('fallback readback ' .. key .. ': ' .. tostring(before) .. ' -> ' .. tostring(after_pool))
                            if before ~= nil and after_pool <= before then
                                if key == def.id and before >= 1 then
                                    error('神器发放未生效（已拥有此唯一物品）：' .. name)
                                end
                                error('神器发放未生效：' .. name)
                            end
                            env.message('当前角色无法直接穿戴，已发入派系装备库：' .. name)
                        end)
                        env.render()
                    end, 0.1)
                    return
                else
                    note('fallback error: ' .. tostring(err_fb))
                end
            end
            set_busy(false)
            env.guard(function()
                note('readback ' .. key .. ': ' .. tostring(before) .. ' -> ' .. tostring(after))
                if before ~= nil and after <= before then
                    if key == def.id and before >= 1 then
                        error('神器发放未生效（已拥有此唯一物品）：' .. name)
                    end
                    error('神器发放未生效：' .. name)
                end
                if use_char then
                    env.message('已赐予 ' .. char_name .. '：' .. name)
                else
                    env.message('已发入派系装备库：' .. name)
                end
            end)
            env.render()
        end, 0.1)
    end

    return api
end
