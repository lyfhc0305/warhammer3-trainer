-- Native-like interfaces for offline replay. No game files are opened here.
local actor = cm:get_faction('player')
local function items(t)
    return {num_items=function() return #t end, item_at=function(_, i) return t[i+1] end}
end
common = common or {}
common.set_context_value = function(key, n) chief_context[key] = n end
common.get_context_value = function(kind, key, property)
    if kind == 'CcoMainUnitRecord' and property == 'IsOwned' then return not excluded_unit[key] end
end
function mock_faction(key, culture, values)
    actor_key, actor_culture = key, culture
    values = values or {}
    balances, capacities, transactions, excluded_unit, chief_context = values, {}, {}, {}, {}
    function actor:name() return actor_key end
    function actor:subculture() return actor_culture end
    function cm:get_local_faction_name() return actor_key end
    function cm:get_faction(name)
        if name == actor_key then return actor end
        if previous_owner and name == previous_owner:name() then return previous_owner end
        return {is_null_interface=function() return true end}
    end
    function cm:remove_effect_bundle(id, name)
        if previous_owner and name == previous_owner:name() then old_bundles[id]=nil; return end
        assert(name==actor:name())
        if not ignore_remove then bundles[id]=nil end
    end
    function actor:has_effect_bundle(id) return bundles[id] ~= nil end
    function actor:influence() return influence or 0 end
    function cm:change_influence(name, delta) assert(name==actor_key); influence=actor:influence()+delta end
    function actor:pooled_resource_manager()
        return {resource=function(_,id)
            return {is_null_interface=function() return balances[id]==nil end,
                value=function() return balances[id] end, maximum_value=function() return capacities[id] end}
        end}
    end
    function cm:faction_add_pooled_resource(name, id, factor, delta)
        assert(name==actor_key and balances[id]~=nil)
        transactions[#transactions+1] = {key=id, factor=factor, delta=delta}
        if not reject_transaction then
            balances[id]=balances[id]+delta
            if on_grant then on_grant(id) end
        end
    end
    function cm:is_local_players_turn() return not enemy_turn end
end
function mock_tamurkhan(strategic, recruits)
    mock_faction('wh3_dlc25_nur_tamurkhan', 'wh3_main_sc_nur_nurgle',
        {wh3_main_nur_infections=110, wh3_dlc25_chieftain_dominance=2})
    local agents = {}
    regiment_group_keys = regiment_group_keys or {}
    for i, def in ipairs(strategic.chieftains) do
        balances[def.id] = i == 1 and 3 or 0
        if i <= recruits then
            local ch = {points=0}
            function ch:cqi() return 500+i end
            function ch:faction() return actor end
            function ch:is_null_interface() return false end
            function ch:has_military_force() return false end
            function ch:character_subtype_key() return def.agent end
            function ch:trait_points(id) assert(id==def.trait); return self.points end
            function ch:is_wounded() return self.wounded end
            agents[def.id] = {ch=ch, def=def}
            characters[#characters+1]=ch
        end
        for _, unit in ipairs(def.units) do
            regiment_group_keys[#regiment_group_keys+1]=unit
            native_pool[unit]={count=0, max=2}
        end
    end
    chief_agents = agents
    function on_grant(id)
        local a = agents[id]
        if not a or skip_promotion then return end
        local function promote()
            if balances[id] >= a.def.second and balances[id] < a.def.third and a.ch.points == 0 then
                a.ch.points=1
            elseif balances[id] >= a.def.third then
                assert(a.ch.points==1, 'First vanilla unlock skipped')
                a.ch.points=2
            end
        end
        if delay_promotion then pending_promotion=promote else promote() end
    end
    mock_plague(false)
end
function mock_plague(festus)
    components, unlocked, blessed = {}, {}, {}
    local function component(key, active)
        components[#components+1]={key=function() return key end,
            has_state=function(_, state)
                if state=='BLESSED' then return blessed[key] end
                return state=='UNLOCKED' and (active or unlocked[key])
            end}
    end
    component('wh3_dlc25_nur_battle_1', true)
    for i=2,7 do component('wh3_dlc25_nur_battle_' .. i) end
    for i=1,6 do if i~=5 then component('wh3_dlc25_nur_force_' .. i) end end
    for i=1,5 do if i~=3 then component('wh3_dlc25_nur_settlement_' .. i) end end
    component('wh3_dlc25_nur_force_5')
    component('wh3_dlc25_nur_force_5_festus')
    component('wh3_dlc25_nur_settlement_3')
    component('wh3_dlc25_nur_settlement_3_festus')
    component('wh3_dlc25_nur_mutation_1')
    component('wh3_dlc25_nur_battle_22')
    function actor:plagues() return {plague_component_list=function() return items(components) end} end
    function cm:set_plague_component_state(f,id,state,on)
        local flags = state=='UNLOCKED' and unlocked or blessed
        assert(f==actor and (state=='UNLOCKED' or state=='BLESSED') and on and not flags[id])
        if not reject_plague then flags[id]=true end
    end
end
function mock_turn(own)
    local who = own and actor or {name=function() return 'ai' end, is_human=function() return false end,
        is_null_interface=function() return false end}
    core:trigger_event('FactionTurnStart', {faction=function() return who end})
end
function mock_switch(name, culture, values)
    local old_key = actor_key
    old_bundles, bundles = bundles, {}
    previous_owner = {is_null_interface=function() return false end, name=function() return old_key end,
        effect_bundles=function() local b={}; for _,entry in pairs(old_bundles) do b[#b+1]=entry end; return items(b) end}
    mock_faction(name, culture, values)
end
function mock_local_target()
    scoped, created, local_calls = {}, 0, {}
    local function manager()
        return {resource=function(_, id) return {
            id=id, is_null_interface=function() return scoped[id]==nil end, value=function() return scoped[id] end}
        end}
    end
    local province = {pooled_resource_manager=manager}
    local reg = {name=function() return 'town' end, is_abandoned=function() return rubble end,
        owning_faction=function() return enemy_town and {is_null_interface=function() return false end,
            name=function() return 'enemy' end} or actor end, province_name=function() return 'province' end,
        province=function() return province end, faction_province=function() return province end}
    function cm:get_region(key) if key=='town' then return reg end end
    function cm:get_or_create_faction_province_persistent_pooled_resource_manager(f,p)
        assert(f==actor and p==province)
        created = created+1
        return manager()
    end
    function cm:pooled_resource_factor_transaction(r, factor, delta)
        assert(scoped[r.id]~=nil)
        local_calls[#local_calls+1]={factor=factor, delta=delta}
        scoped[r.id]=scoped[r.id]+delta
    end
    function cm:change_corruption_in_province_by(p, id, delta, factor)
        assert(p=='province' and factor=='post_battle_corruption_swing')
        scoped[id]=scoped[id]+delta
    end
    function choose_town() core:trigger_event('SettlementSelected', {region=function() return reg end}) end
    function choose_army(i)
        characters[i].military_force=function() return {pooled_resource_manager=manager, faction=function() return actor end,
            is_armed_citizenry=function() return i==4 end} end
        core:trigger_event('CharacterSelected', {character=function() return characters[i] end})
    end
end
