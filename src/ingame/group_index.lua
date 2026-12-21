-- Recruitment and character scans use separate table lists and read budgets.
-- No scripts from packs, no dependency paths and no arbitrary working directories.
-- Keep only IDs, not file handles or engine objects, between campaign updates.
local function create_group_index(trace,categories,base_pools,characters)
    local sub,find,byte=string.sub_lua or string.sub,string.find_lua or string.find,string.byte_lua or string.byte
    local layouts=characters and characters.layouts or categories and categories.layouts or {}
    local renown_source='wh3_main_regiments_of_renown_pool'
    base_pools=base_pools or {}
    local function num(s,p,n)
        local value=0
        for i=p+n-1,p,-1 do value=value*256+byte(s,i) end
        return value
    end
    local function rows(table_name,s)
        local pos=1
        local function get(n)
            local value=num(s,pos,n)
            pos=pos+n
            return value
        end
        local function key()
            local n=get(2)
            assert(n<=240 and pos+n<=#s+1)
            local id=sub(s,pos,pos+n-1)
            pos=pos+n
            return id
        end
        local function optional()
            local present=get(1)
            if present==1 then
                local v=key()
                return v~='' and v or nil
            end
            assert(present==0)
        end
        if sub(s,1,4)=='\253\254\252\255' then pos=7+num(s,5,2)*2 end
        local v=0
        if sub(s,pos,pos+3)=='\252\253\254\255' then pos=pos+4; v=get(4) end
        assert(get(1)==1)
        local count=get(4)
        assert(count<=4096)
        local out={}
        if characters then
            local plan=assert(layouts[table_name][v],'unknown character table version')
            for i=1,count do
                local row={}
                for _,op in ipairs(plan) do
                    local value
                    if op[1]=='b' then
                        local flag=get(1)
                        assert(flag==0 or flag==1)
                        value=flag==1
                    elseif op[1]=='i' then value=get(4)
                    elseif op[1]=='f' then pos=pos+4
                    elseif op[1]=='q' then pos=pos+8
                    elseif op[1]=='s' then
                        if op[2]=='' then
                            local n=get(2)
                            assert(pos+n<=#s+1)
                            pos=pos+n
                        else value=key() end
                    elseif op[1]=='o' then
                        if op[2]=='' then
                            local p=get(1)
                            assert(p==0 or p==1)
                            if p==1 then
                                local n=get(2)
                                assert(pos+n<=#s+1)
                                pos=pos+n
                            end
                        else value=optional() end
                    else error('unknown character field') end
                    assert(pos<=#s+1)
                    if op[2]~='' then row[op[2]]=value end
                end
                out[i]=row
            end
            assert(pos==#s+1)
            return out
        end
        if layouts[table_name] then
            local plan=assert(layouts[table_name][v],'unknown category table version')
            for i=1,count do
                local from,to
                for _,op in ipairs(plan) do
                    if type(op)=='number' then
                        pos=pos+op
                    elseif op=='key' then from=key()
                    elseif op=='value' then to=key()
                    else
                        local present=op=='optional' and get(1) or 1
                        assert(present==0 or present==1)
                        if present==1 then
                            local n=get(2)
                            pos=pos+n
                        end
                    end
                end
                assert(pos<=#s+1)
                if from~='' and to~='' and not out[from] then out[from]=to end
            end
            -- Commit mappings only after the entire table has been checked.
            assert(pos==#s+1)
            return out
        end
        for i=1,count do
            local r={}
            if table_name=='mercenary_unit_groups_tables' then
                assert(v>=1 and v<=3)
                pos=pos+4
                r.group=key()
                pos=pos+4
                r.unit=key()
                pos=pos+(v==3 and 9 or 5)
            elseif table_name=='mercenary_pool_to_groups_junctions_tables' then
                assert(v==1 or v==3)
                r.group=key()
                -- Keep the primary key as bytes; a float can round distinct I32s.
                r.id=sub(s,pos+4,pos+7)
                pos=pos+8
                r.pool=key()
                r.faction=optional()
                r.culture=optional()
                optional()
            else
                assert(table_name=='mercenary_pools_tables' and v>=0 and v<=2)
                r.pool=key()
                r.source=optional()
                if v==1 then r.ui=optional() end
            end
            out[i]=r
        end
        assert(pos==#s+1)
        return out
    end
    local accepted={mercenary_unit_groups_tables=true,mercenary_pool_to_groups_junctions_tables=true,mercenary_pools_tables=true}
    local function catalog(f)
        local h=f:read(28)
        assert(#h==28 and sub(h,1,4)=='PFH5')
        local flags,dep,count,size=num(h,5,4),num(h,13,4),num(h,17,4),num(h,21,4)
        assert(flags%64<16 and flags<128 and dep<=1048576 and count<=100000 and size<=8388608)
        local offset=28+dep+size
        -- Lua 5.1 on Windows may report -1 for the end of a >2 GiB pack.
        -- Its index and small DB entries near the start are still readable.
        local total=f:seek('end',0)
        if total==-1 then total=nil end
        assert((not total or offset<=total) and f:seek('set',28+dep)==28+dep)
        local idx=f:read(size)
        assert(#idx==size)
        local idx_low=idx:lower()
        if characters then
            if not find(idx_low,'agent_subtypes_tables',1,true)
                and not find(idx_low,'character_skill_node_sets_tables',1,true)
                and not find(idx_low,'main_units_tables',1,true) then return {},{} end
        elseif not find(idx_low,'mercenary_',1,true) and not find(idx_low,'main_units_tables',1,true)
            and not find(idx_low,'ui_unit_groupings_tables',1,true) then return {},{} end
        -- Keep both words exact even when Lua numbers have a 24-bit mantissa.
        -- Large skipped textures can themselves be bigger than 16 MiB.
        local high,low=math.floor(offset/65536),offset%65536
        local pos,items,ui=1,{},{}
        local skipped,ui_skipped=0,0
        for _=1,count do
            local n,blocks=num(idx,pos,2),num(idx,pos+2,2)
            pos=pos+(flags>=64 and 8 or 4)
            local compressed=byte(idx,pos)
            local stop=find(idx,'\0',pos+1,true)
            assert(stop and stop-pos<2048)
            local tab=sub(idx_low,pos+1,stop-1):match('^db[/\\]([%w_]+)[/\\]')
            if not characters and accepted[tab] then
                local bytes=blocks*65536+n
                if bytes>0 and bytes<=131072 and #items<128 and compressed<=1 then
                    items[#items+1]={high=high,low=low,size=bytes,z=compressed==1,tab=tab}
                else skipped=skipped+1 end
            elseif layouts[tab] then
                local bytes=blocks*65536+n
                if bytes>0 and bytes<=1048576 and #ui<512 and compressed<=1 then
                    ui[#ui+1]={high=high,low=low,size=bytes,z=compressed==1,tab=tab}
                else ui_skipped=ui_skipped+1 end
            end
            low=low+n
            high=high+blocks+math.floor(low/65536)
            low=low%65536
            assert(high<=1048576)
            pos=stop+1
        end
        -- One rounded conversion for comparison only, never for seeking.
        assert(pos==#idx+1 and (not total or high*65536+low==total))
        return items,ui,skipped,ui_skipped
    end
    local function empty()
        return {groups={},links={},pools={},unit_groups={},parents={},complete=false}
    end
    local data=empty()
    local function valid(s) return s and s:match('^[%w_.%-]+$') end
    local api={}
    function api.category(id,class_name)
        if not categories then return end
        -- Resolve after *all* mods, since the unit and its custom grouping can
        -- come from different packs. ClassName is only an unambiguous fallback.
        local group=data.unit_groups[id]
        local parent=data.parents[group] or categories.groups[group]
        if not parent then parent=categories.classes[class_name] end
        return categories.parents[parent]
    end
    local function index_plan(plan,later,done)
        local names,dirs=plan.names,plan.dirs
        local db,seen_links=empty(),{}
        if characters then db.characters={types={},subtypes={},castes={}} end
        db.complete=not plan.partial
        local index,total,opened,checked=0,0,0,0
        local ui_total,ui_checked,ui_skipped,ui_attempts=0,0,0,0
        -- All primary keys follow the same order as the installer's catalog.
        -- Base game records are consulted only after all enabled overrides.
        local function insert(r)
            if (r.group and not valid(r.group)) or (r.pool and not valid(r.pool))
                or (r.source and r.source~='' and not valid(r.source)) then db.complete=false; return end
            if r.unit then
                if not db.groups[r.group] then db.groups[r.group]=r.unit end
            elseif r.group then
                if seen_links[r.id] then return end
                seen_links[r.id]=true
                local links=db.links[r.group] or {}
                db.links[r.group]=links
                if #links<64 then links[#links+1]=r else db.complete=false end
            elseif not db.pools[r.pool] then db.pools[r.pool]=r end
        end
        local function read_table(f,item,is_ui)
            -- A large seek argument can round too. Seek to an exact multiple
            -- of 256 bytes, then discard the small prefix in the read buffer.
            local skip=item.low%256
            local aligned=item.high*65536+(item.low-skip)
            assert(item.high<32768 and aligned+item.size+skip<2147483648,'entry outside Windows seek range')
            assert(f:seek('set',aligned)==aligned,'DB seek failed')
            local raw=f:read(item.size+skip)
            assert(raw and #raw==item.size+skip,'short DB read')
            if skip>0 then raw=sub(raw,skip+1) end
            if item.z then
                local limit=characters and is_ui and math.min(1048576,8388608-ui_total) or 131072
                raw=decode_group_frame(raw,limit)
            end
            return raw
        end
        local function read_one(f,item)
            local raw=read_table(f,item)
            total=total+#raw
            assert(total<=2097152)
            for _,r in ipairs(rows(item.tab,raw)) do insert(r) end
            checked=checked+1
        end
        local function read_category(f,item)
            local raw=read_table(f,item,true)
            ui_total=ui_total+#raw
            assert(ui_total<=8388608)
            if characters then
                characters.add(db.characters,item.tab,rows(item.tab,raw),names[index])
                ui_checked=ui_checked+1
                return
            end
            local dest=item.tab=='main_units_tables' and db.unit_groups or db.parents
            for k,v in pairs(rows(item.tab,raw)) do
                -- The first enabled pack wins, as in the installer catalog.
                if not dest[k] then dest[k]=v end
            end
            ui_checked=ui_checked+1
        end
        local function process(f)
            local items,ui,skipped,ignored=catalog(f)
            if skipped and skipped>0 then
                db.complete=false
                trace('mod table limits',names[index],skipped)
            end
            ui_skipped=ui_skipped+(ignored or 0)
            for _,item in ipairs(items) do
                if total>=2097152 or checked>=512 then db.complete=false; break end
                local ok,err=pcall(read_one,f,item)
                if not ok then
                    db.complete=false
                    trace('mod table skipped',names[index],item.tab,item.high,item.low,tostring(err))
                end
            end
            -- UI metadata never consumes the recruitment budget or changes
            -- whether a unit with no known group needs a native retry.
            for _,item in ipairs(ui) do
                if ui_total>=8388608 or ui_attempts>=2048 then ui_skipped=ui_skipped+1; break end
                ui_attempts=ui_attempts+1
                local ok,err=pcall(read_category,f,item)
                if not ok then
                    ui_skipped=ui_skipped+1
                    if ui_skipped<=8 then trace('mod category skipped',names[index],item.tab,tostring(err)) end
                end
            end
        end
        local probes=0
        local function next_mod()
            index=index+1
            local name=names[index]
            if not name then
                db.warning=not db.complete or ui_skipped>0
                if characters then return done(db) end
                trace('mod groups indexed',opened,checked,db.complete,plan.source)
                trace('mod category tables',ui_checked,ui_skipped)
                return done(db)
            end
            local function open_pack()
                local fixed=plan.fixed and plan.fixed[name:lower()]
                if fixed then return io.open(fixed..name,'rb') end
                local f=io.open('data/'..name,'rb')
                if f then return f end
                local hint=plan.hint_dirs and plan.hint_dirs[index]
                if hint then
                    f=io.open(hint..name,'rb')
                    if f then return f end
                end
                if dirs[index] and dirs[index]~=hint then
                    f=io.open(dirs[index]..name,'rb')
                    if f then return f end
                end
                for j,dir in ipairs(dirs) do
                    if probes>=16384 then break end
                    if j~=index and dir~=hint then
                        probes=probes+1
                        f=io.open(dir..name,'rb')
                        if f then return f end
                    end
                end
            end
            local success,f=pcall(open_pack)
            if success and f then
                local good,err=pcall(process,f)
                f:close()
                if good then opened=opened+1
                else db.complete=false; trace('mod index skipped',name,tostring(err)) end
            else db.complete=false; trace('mod index unavailable',name) end
            later(next_mod,0.03)
        end
        next_mod()
    end
    function api.load(later,done,live)
        if data.loaded then return done() end
        local plans=read_mod_lists(trace)
        local n,best,score,needed=0,nil,-1,0
        for _ in pairs(live or {}) do needed=needed+1 end
        -- Launchers can leave more than one list behind. Compare coverage of
        -- the live roster without ever merging records between profiles.
        local function next_plan()
            n=n+1
            if not plans[n] or (not characters and best and score==needed and best.complete) then
                data=best or empty()
                if characters then
                    trace('mod characters',data.source or 'none',data.matches and #data.matches or 0,data.warning or not best)
                    return done(data.matches or {},data.warning or not best)
                end
                if not best and needed>0 then data.warning=true end
                data.loaded=true
                trace('mod list selected',data.source or 'none',score,needed)
                return done()
            end
            index_plan(plans[n],later,function(db)
                db.source=plans[n].source
                if characters then
                    db.matches=characters.resolve(db.characters)
                    db.characters=nil
                    if #db.matches>score or (#db.matches==score and best.warning and not db.warning) then
                        best,score=db,#db.matches
                    end
                    return next_plan()
                end
                local hits,count={},0
                for _,id in pairs(db.groups) do hits[id]=true end
                for id in pairs(live or {}) do
                    if hits[id] or db.unit_groups[id] then count=count+1 end
                end
                if count>score or (count==score and db.complete and not best.complete) then
                    best,score=db,count
                end
                next_plan()
            end)
        end
        next_plan()
    end
    function api.warning() return data.warning==true end
    function api.match(id,f)
        local best,score,unknown,unknown_rank
        local faction=f:name()
        local culture=f.subculture and f:subculture()
        for group,unit in pairs(data.groups) do
            if id==unit then
                local function consider(link)
                    local pool=link.pool
                    local info=data.pools[pool] or base_pools[pool]
                    local rank=(link.faction==faction and 16 or not link.faction and 8 or 0)
                        +(link.culture and link.culture==culture and 4 or not link.culture and 2 or 0)
                    if not info and pool~=renown_source then
                        if not unknown_rank or rank>unknown_rank then unknown,unknown_rank=group,rank end
                        return
                    end
                    local source=info and info.source
                    if not source or source=='' then source=pool end
                    if source==renown_source then rank=rank+1 end
                    local token=group..'/'..pool
                    if not score or rank>score or (rank==score and token<best.token) then
                        best,score={group=group,source=source,pool=pool,token=token},rank
                    end
                end
                if data.links[group] then
                    for _,link in ipairs(data.links[group]) do consider(link) end
                elseif not unknown then unknown=group end
            end
        end
        -- An unreadable player-specific source must not be silently replaced
        -- with a lower-priority route intended for another faction.
        if best and (not unknown_rank or score>=unknown_rank) then return best end
        -- A known group with a lost junction/source is neither proof of a
        -- generic RoR route nor grounds for a second, paid recruitment path.
        if unknown then return {group=unknown,missing_source=true} end
        -- An unavailable pack index does not prove that the unit has no group.
        if not data.complete then return {group=id,source=renown_source,unconfirmed=true} end
    end
    return api
end
