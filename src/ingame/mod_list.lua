-- Only fixed launcher files are read. Paths supplied by a list never reach
-- io.open: keep bare pack names and rebuild Workshop paths from numeric IDs.
local function read_mod_lists(trace)
    local sub,byte,find=string.sub_lua or string.sub,string.byte_lua or string.byte,string.find_lua or string.find
    local function decode(s)
        local mark=sub(s,1,2)
        local le,be=mark=='\255\254',mark=='\254\255'
        if not (le or be or byte(s,1)==0 or byte(s,2)==0) then
            return (s:gsub('^\239\187\191',''))
        end
        assert(#s%2==0)
        local pos=(le or be) and 3 or 1
        be=be or (not le and byte(s,1)==0)
        local function word()
            local a,b=byte(s,pos),byte(s,pos+1)
            pos=pos+2
            if be then return a*256+b end
            return b*256+a
        end
        local result,char,floor={},string.char,math.floor
        while pos<=#s do
            local n=word()
            if n>=55296 and n<56320 then
                local low=word()
                assert(low>=56320 and low<57344)
                n=65536+(n-55296)*1024+low-56320
            end
            assert(n<55296 or n>=57344)
            if n<128 then result[#result+1]=char(n)
            elseif n<2048 then result[#result+1]=char(192+floor(n/64),128+n%64)
            elseif n<65536 then result[#result+1]=char(224+floor(n/4096),128+floor(n/64)%64,128+n%64)
            else result[#result+1]=char(240+floor(n/262144),128+floor(n/4096)%64,128+floor(n/64)%64,128+n%64) end
        end
        return table.concat(result)
    end
    local function parse(s,source)
        local dirs,names,seen,excluded,hint_by_key,fixed={},{},{},{},{},{}
        local partial,last_dir=false,nil
        local function add_dir(id)
            if not id or #id>15 then return nil end
            local dir='../../workshop/content/1142710/'..id..'/'
            if not seen[id] then
                if #dirs>=1024 then partial=true; return dir end
                dirs[#dirs+1]=dir
                seen[id]=true
            end
            return dir
        end
        local function directive(command,value)
            if command=='add_working_directory' or command=='working_directory' then
                local id=value:gsub('\\','/'):lower():match('/workshop/content/1142710/(%d+)/?$')
                local dir=add_dir(id)
                if dir then last_dir=dir end
            elseif command=='mod' or command=='exclude_pack_file' then
                local dir=last_dir
                local norm=value:gsub('\\','/')
                local wid,wfile=norm:lower():match('/workshop/content/1142710/(%d+)/([^/]+%.pack)$')
                if wid and wfile then
                    dir=add_dir(wid)
                    if not dir then partial=true; return end
                    value=norm:match('([^/]+)$') or value
                    fixed[value:lower()]=dir
                elseif norm:lower():match('/common/total war warhammer iii/data/[^/]+%.pack$')
                    or norm:lower():match('^data/[^/]+%.pack$') then
                    value=norm:match('([^/]+)$')
                    fixed[value:lower()]='data/'
                end
                local key=value:lower()
                local stem=key:match('^([^%.]+)%.')
                stem=stem and stem:match('^(.*%S)')
                if #value>240 or value:match('[/\\:%c"<>|?*]') or find(value,'..',1,true)
                    or stem=='con' or stem=='nul' or stem=='aux' or stem=='prn'
                    or (stem and (stem:match('^com%d$') or stem:match('^lpt%d$')))
                    or not key:match('%.pack$') then partial=true; return end
                if command=='exclude_pack_file' then excluded[key]=true
                elseif not seen[key] then
                    if #names>=1024 then partial=true; return end
                    names[#names+1]=value
                    seen[key]=true
                    if dir then hint_by_key[key]=dir end
                end
            end
        end
        -- A comment ends the entire line, not just one semicolon-delimited
        -- directive. A semicolon inside a quoted path is ordinary text.
        for raw in s:gmatch('[^\r\n]+') do
            local line=raw..';'
            local start,quoted=1,false
            for pos in line:gmatch('()[;"#/%-]') do
                local c=sub(line,pos,pos)
                if c=='"' then quoted=not quoted
                elseif not quoted and (c==';' or c=='#' or sub(line,pos,pos+1)=='//'
                    or sub(line,pos,pos+1)=='--') then
                    local part=sub(line,start,pos-1)
                    if #part>4096 then partial=true
                    else
                        local cmd,arg=part:match('^%s*([%w_]+)%s+(.+)$')
                        if cmd then
                            local value=arg:match('^"([^"]+)"%s*$')
                            if not find(arg,'"',1,true) then value=arg:match('^(.*%S)') end
                            if value then directive(cmd:lower(),value) else partial=true end
                        end
                    end
                    if c~=';' then break end
                    start=pos+1
                end
            end
            if quoted then partial=true end
        end
        local active,hint_dirs={},{}
        for _,name in ipairs(names) do
            local low=name:lower()
            if not excluded[low] then
                active[#active+1]=name
                hint_dirs[#active]=hint_by_key[low]
            end
        end
        return {source=source,names=active,dirs=dirs,hint_dirs=hint_dirs,fixed=fixed,partial=partial}
    end
    local function read(path,source)
        local file=io.open(path,'rb')
        if not file then return end
        local ok,s=pcall(function() return file:read(524289) end)
        file:close()
        assert(ok and s and #s<=524288)
        return parse(decode(s),source)
    end
    local function getenv(key)
        if not os or not os.getenv then return end
        local ok,v=pcall(os.getenv,key)
        if ok and type(v)=='string' then return v end
    end
    local hint=getenv('WH3PT_MOD_LIST')
    local plans,seen={},{}
    local function add(path,source)
        local ok,plan=pcall(read,path,source)
        if not ok then trace('mod list invalid',source); return end
        if not plan or #plan.names==0 then return end
        local key=table.concat(plan.names,'\0')..'\0\0'..table.concat(plan.dirs,'\0')
        if not seen[key] then plans[#plans+1]=plan; seen[key]=true end
    end
    -- A known launch argument must not fall through into a stale profile.
    if hint=='mod_list.txt' or hint=='used_mods.txt' then
        add(hint,hint)
        return plans
    end
    add('used_mods.txt','used_mods.txt')
    add('mod_list.txt','mod_list.txt')
    local app=getenv('APPDATA')
    if app and app:match('^%a:[/\\]') and not find(app,'..',1,true) then
        local ca=app:gsub('\\','/')..'/The Creative Assembly/'
        add(ca..'TWMM/games/wh3/used_mods.txt','TWMM/games/wh3/used_mods.txt')
        add(ca..'TWMM/used_mods.txt','TWMM/used_mods.txt')
        add(ca..'Warhammer3/scripts/user.script.txt','user.script.txt')
    end
    return plans
end
