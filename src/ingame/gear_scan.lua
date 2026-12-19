-- Single-player census only. No grants, game DB writes or CCO handles across callbacks.
local function create_gear_scan(env)
    local api, M = {}, env.model
    local sub = string.sub_lua or string.sub
    local snapshot_limit = 16000000
    -- Match the desktop reader's framing. A failed write may leave a valid
    -- header, or even a complete last row, without the final count.
    local function complete_snapshot(data, expected)
        if type(data)~='string' or #data>snapshot_limit or sub(data,-1)~='\n' then return false end
        local seen,count,ended={},-1,false
        for line in data:gmatch('([^\n]*)\n') do
            if ended or #line>8192 then return false end
            if sub(line,-1)=='\r' then line=sub(line,1,-2) end
            if count<0 then
                if line~=expected then return false end
                count=0
            elseif count>0 and line=='END\t'..count then
                ended=true
            else
                local key,score=line:match('^([^\t]+)\t[^\t]*\t[^\t]*\t([^\t]*)\t[^\t]*\t[^\t]*\t[^\t]*\t[^\t]*\t[^\t]*$')
                if not key or #key>512 or key:match('%c') or seen[key] or count>=50000
                    or sub(key:lower(),1,6)=='wh3pt_' then return false end
                if score~='' then
                    local digits=score:match('^%-?(%d+)$') or score:match('^%-?(%d+)%.0+$')
                    if not digits or #digits>10 then return false end
                end
                seen[key]=true
                count=count+1
            end
        end
        return ended and seen[env.seed]
    end
    local function loc(key)
        for _,host in ipairs({common or false,effect or false}) do
            if host and host.get_localised_string then
                local ok,s=pcall(host.get_localised_string,key)
                if ok and type(s)=='string' and s~=key and s~='' then return s end
            end
        end
    end
    local function source()
        local s=loc('wh3pt_gear_source')
        if s and #s==64 and s:match('^[0-9a-f]+$') then return s end
        -- The previous format only has a catalog token. The desktop reader
        -- must additionally match the installed package's source signature.
        local tag=(loc('wh3pt_mod_gear_manifest') or ''):match('|([0-9a-f]+)$')
        if tag and #tag==16 then return tag end
    end
    local function field(rec,prop)
        local ok,v=pcall(function() return rec:Call(prop) end)
        if ok then return v end
        return nil
    end
    local function clean(v,limit)
        if type(v)~='string' or #v>limit then return '' end
        return (v:gsub('%c',' '))
    end
    local function query(which)
        if which==1 then return cco('CcoCampaignRoot',''),'DatabaseRecords("CcoAncillaryRecord")' end
        if which==2 then return cco('CcoAncillaryRecord',env.seed),'RecordList' end
        return cco('CcoCampaignRoot',''),'DefaultDatabaseRecord("CcoAncillaryRecord").RecordList'
    end
    local function discover()
        for _,mode in ipairs({2,1,3}) do
            local ok,host,path=pcall(query,mode)
            if ok and host then
                local size=field(host,path..'.Size')
                if type(size)=='number' and size>0 and size<=50000 then
                    local first=field(host,path..'.At(0)')
                    if first and field(first,'Key') then return size,mode end
                end
                local rows=field(host,path)
                if type(rows)=='table' and #rows>0 and #rows<=50000 then
                    local keys={}
                    for i=1,#rows do keys[i]=assert(field(rows[i],'Key')) end
                    return #keys,nil,keys
                end
            end
        end
        error('游戏未返回装备列表')
    end
    function api.request(manual)
        if cm:is_multiplayer() or M.gear_scanning then return end
        if M.gear_incompatible then
            if manual then env.message('游戏版本已变化，请更新主包后重扫',true) end
            return
        end
        local stamp=source()
        if not cco or not env.seed then
            if manual then env.message('战役装备数据尚未就绪，请稍后重扫',true) end
            return
        end
        if not manual and stamp and io and io.open then
            local expected='WH3PT-GEAR-1\t'..env.game..'\t'..stamp
            local ok_f,f=pcall(io.open,'wh3pt_gear_scan.txt','rb')
            if ok_f and f then
                local ok_r,complete=pcall(function()
                    return complete_snapshot(f:read(snapshot_limit+1),expected)
                end)
                pcall(function() f:close() end)
                if ok_r and complete then
                    M.gear_scan_status='本配置已扫描，可在 F9 神器页点击「重扫装备」更新'
                    return
                end
            end
        end
        M.gear_scanning=true
        local size,mode,keys,pos,seen,lines,count=nil,nil,nil,0,{},{},0
        local function finish(text,failed)
            M.gear_scanning=false
            M.gear_scan_status=text
            if manual then env.message(text,failed) end
            env.refresh()
        end
        local run
        local function batch()
            if not size then
                size,mode,keys=discover()
                -- A first campaign has no pack signature. Keep these
                -- observations separate from the signed-list format.
                lines[1]=stamp and ('WH3PT-GEAR-1\t'..env.game..'\t'..stamp)
                    or ('WH3PT-GEAR-2\t'..env.game..'\tcampaign')
            end
            local host,path
            if mode then host,path=query(mode) end
            for i=pos,math.min(size,pos+40)-1 do
                local rec
                if mode then rec=field(host,path..'.At('..i..')')
                else rec=cco('CcoAncillaryRecord',keys[i+1]) end
                local key=field(rec,'Key')
                assert(type(key)=='string' and key~='' and not seen[key] and not key:match('%c'))
                seen[key]=true
                if sub(key:lower(),1,6)~='wh3pt_' then
                    local score=tonumber(field(rec,'UniquenessScore'))
                    local name=clean(field(rec,'OnscreenName'),800)
                    local tier=clean(field(rec,'RarityState'),80)
                    local category=clean(field(rec,'CategoryContext.Category'),120)
                    lines[#lines+1]=table.concat({key,name,tier,score and tostring(score) or '',category,'','','',''},'\t')
                    count=count+1
                end
                pos=pos+1
            end
            if pos<size then env.callback(run,0.15); return end
            assert(seen[env.seed] and source()==stamp and count>0)
            lines[#lines+1]='END\t'..count
            local data=table.concat(lines,'\n')..'\n'
            assert(#data<=snapshot_limit)
            local file=assert(io.open('wh3pt_gear_scan.txt','wb'))
            local ok,written,why=pcall(function() return file:write(data) end)
            local closed,err=file:close()
            assert(ok and (written or not why) and (closed or not err))
            local msg='已扫描 '..count..' 条原始记录，退出游戏后打开「Mod 预加载」核对补全'
            if not stamp then
                if M.gear_missing_reason=='pack_not_enabled' then
                    msg='已扫描 '..count..' 条原始记录；检测到预加载包未启用，退出后在启动器勾选 wh3pt_mod_elites.pack 即可生效'
                elseif M.gear_missing_reason=='no_gear_option' then
                    msg='已扫描 '..count..' 条原始记录；当前预加载包未勾选装备，退出后打开「Mod 预加载」勾选装备并刷新'
                end
            end
            finish(msg,false)
        end
        run=function()
            if cm:is_multiplayer() then M.gear_scanning=false; return end
            local ok,err=pcall(batch)
            if not ok then
                (ModLog or out)('[WH3PT] gear scan: '..tostring(err))
                finish('装备扫描未完成，请重扫或检查游戏目录写入权限',true)
            end
        end
        env.callback(run,manual and 0.05 or 5)
    end
    return api
end
