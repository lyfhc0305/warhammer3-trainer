-- RFC 8878, bounded Zstandard frames used for PFH5 DB entries.
-- Read only. No dictionaries, external libraries, scripts or unbounded output.
-- Unsupported encodings and malformed streams fail inside the caller's pcall.
local function decode_group_frame(data,limit)
    local floor, byte, sub = math.floor, string.byte_lua or string.byte, string.sub_lua or string.sub
    local function log2(n)
        assert(n>0)
        local v=0
        while n>=2 do n=floor(n/2); v=v+1 end
        return v
    end
    local pos,last=1,#data
    local function take(n)
        assert(n>=0 and pos+n<=last+1)
        local s=sub(data,pos,pos+n-1)
        pos=pos+n
        return s
    end
    local function number(n)
        assert(pos+n<=last+1)
        local v=0
        for i=pos+n-1,pos,-1 do v=v*256+byte(data,i) end
        pos=pos+n
        return v
    end
    local expected=number(4)
    assert(expected>0 and expected<=(limit or 65536) and take(4)=='\040\181\047\253','unsupported DB compression')
    local desc=number(1)
    assert(desc%4==0 and floor(desc/8)%4==0)
    local single=floor(desc/32)%2==1
    local window=expected
    if not single then
        local wd=number(1)
        window=2^(10+floor(wd/8))*(1+wd%8/8)
    end
    local sizebytes=({[0]=single and 1 or 0,2,4,8})[floor(desc/64)]
    if sizebytes>0 then assert(number(sizebytes)+(sizebytes==2 and 256 or 0)==expected) end
    local frame_end=#data-(floor(desc/4)%2)*4
    local block_max=math.min(window,131072)
    local output,rep,tables,inflate={}, {1,4,8}, {}
    local ceiling

    -- Tables read forward, sequence codes and literal streams read backward.
    local function bits(start,n)
        if n==0 then return 0 end
        assert(n<=24 and start+n<=last*8)
        local first,finish=floor(start/8)+1,floor((start+n-1)/8)+1
        local v=byte(data,finish)%2^((start+n-1)%8+1)
        for i=finish-1,first+1,-1 do v=v*256+byte(data,i) end
        local shift=start%8
        if first==finish then return floor(v/2^shift) end
        return v*2^(8-shift)+floor(byte(data,first)/2^shift)
    end
    local function stream(first,finish)
        assert(finish>=first and finish<=last)
        local base=(first-1)*8
        local count=(finish-first)*8+log2(byte(data,finish))
        return function(n,peek)
            if not n then return count end
            if peek and n>count then return bits(base,count)*2^(n-count) end
            assert(n<=count)
            if not peek then count=count-n; return bits(base+count,n) end
            return bits(base+count-n,n)
        end
    end
    local function build(log,counts)
        local length=2^log
        local top,step,cursor=length-1,length/2+length/8+3,0
        local symbols,next_index,states={},{},{}
        for i,w in ipairs(counts) do
            if w==-1 then symbols[top]=i; top=top-1 end
            next_index[i]=math.abs(w)
        end
        for i,w in ipairs(counts) do
            for _=1,w do
                symbols[cursor]=i
                repeat cursor=(cursor+step)%length until cursor<=top
            end
        end
        assert(cursor==0)
        for slot=0,length-1 do
            local i=symbols[slot]
            local v=next_index[i]
            local n=log-log2(v)
            states[slot]={symbol=i-1,bits=n,base=v*2^n-length}
            next_index[i]=v+1
        end
        return states,log
    end
    local function distribution(maxlog,maxsymbol)
        local cursor=(pos-1)*8
        local function get(n)
            local x=bits(cursor,n)
            cursor=cursor+n
            return x
        end
        local log=get(4)+5
        assert(log<=maxlog)
        local weights,remain={},2^log+1
        while remain>1 do
            assert(#weights<=maxsymbol)
            local n=log2(remain)
            local threshold=2^n
            local pivot=2*threshold-1-remain
            local w=bits(cursor,n)
            if w<pivot then w=get(n) else
                w=get(n+1)
                if w>=threshold then w=w-pivot end
            end
            w=w-1
            weights[#weights+1]=w
            remain=remain-math.abs(w)
            if w==0 then
                local skip
                repeat
                    skip=get(2)
                    for _=1,skip do weights[#weights+1]=0 end
                    assert(#weights<=maxsymbol+1)
                until skip<3
            end
        end
        assert(remain==1)
        pos=math.ceil(cursor/8)+1
        return build(log,weights)
    end
    local function huffman()
        local header=number(1)
        local w={}
        if header>=128 then
            for i=1,header-127,2 do
                local pair=number(1)
                w[i]=floor(pair/16)
                if i<header-127 then w[i+1]=pair%16 end
            end
        else
            local finish=pos+header-1
            local tab,log=distribution(6,11)
            local read=stream(pos,finish)
            local a,b=tab[read(log)],tab[read(log)]
            while true do
                assert(#w<255)
                w[#w+1]=a.symbol
                if read()<a.bits then w[#w+1]=b.symbol; break end
                a,b=b,tab[a.base+read(a.bits)]
            end
            pos=finish+1
        end
        local sum=0
        for _,v in ipairs(w) do
            assert(v<=11)
            if v>0 then sum=sum+2^(v-1) end
        end
        local depth=log2(sum)+1
        local rest=2^depth-sum
        assert(depth<=11 and rest==2^log2(rest))
        w[#w+1]=log2(rest)+1
        local dict={}
        for v=1,depth do
            for i,weight in ipairs(w) do
                if v==weight then
                    local row={char=string.char(i-1),bits=depth+1-v}
                    for _=1,2^(v-1) do dict[#dict+1]=row end
                end
            end
        end
        return function(n,finish)
            local read=stream(pos,finish)
            local result={}
            for i=1,n do
                local row=dict[1+read(depth,true)]
                result[i]=row.char
                read(row.bits)
            end
            assert(read()==0)
            pos=finish+1
            return table.concat(result)
        end
    end
    local function literals()
        local first=byte(data,pos)
        local fmt,mode=floor(first/4)%4,first%4
        if mode<=1 then
            local n
            if fmt%2==0 then n=floor(number(1)/8) else n=floor(number(fmt==1 and 2 or 3)/16) end
            assert(n<=ceiling-#output)
            if mode==0 then return take(n) end
            return string.rep(take(1),n)
        end
        local width=({[0]=10,10,14,18})[fmt]
        -- A combined literal header can be 40 bits wide.
        local at=(pos-1)*8+4
        pos=pos+(width*2+4)/8
        local n,finish=bits(at,width),pos+bits(at+width,width)-1
        assert(n<=ceiling-#output and finish<=last)
        if mode==2 then inflate=huffman() end
        assert(inflate,'missing literal tree')
        if fmt==0 then return inflate(n,finish) end
        local a,b,c=number(2),number(2),number(2)
        local chunk=math.ceil(n/4)
        assert(3*chunk<=n)
        local segments={}
        for _,length in ipairs({a,b,c}) do segments[#segments+1]=inflate(chunk,pos+length-1) end
        segments[4]=inflate(n-3*chunk,finish)
        return table.concat(segments)
    end
    local function append(raw)
        assert(#output+#raw<=ceiling)
        for i=1,#raw do output[#output+1]=sub(raw,i,i) end
    end
    local function compressed()
        local literal=literals()
        local count=number(1)
        if count==0 then assert(pos==last+1); return append(literal) end
        if count==255 then count=number(2)+32512
        elseif count>=128 then count=(count-128)*256+number(1) end
        assert(count<=(ceiling-#output)/3)
        local modes=number(1)
        assert(modes%4==0)
        local function decoder(shift,log,default)
            local mode=floor(modes/2^shift)%4
            if mode==0 then tables[shift]={build(log,default)}
            elseif mode==1 then
                local symbol=number(1)
                assert(symbol<#default)
                tables[shift]={{[0]={symbol=symbol,bits=0,base=0}},0}
            elseif mode==2 then
                tables[shift]={distribution(log+3,#default-1)}
            end
            local prev=assert(tables[shift],'missing sequence table')
            return prev[1],prev[2]
        end
        local lt,lb=decoder(6,6,{4,3,2,2,2,2,2,2,2,2,2,2,2,1,1,1,2,2,2,2,2,2,2,2,2,3,2,1,1,1,1,1,-1,-1,-1,-1})
        local ot,ob=decoder(4,5,{1,1,1,1,1,1,2,2,2,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,-1,-1,-1,-1,-1})
        local mt,mb=decoder(2,6,{1,4,3,2,2,2,2,2,2,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,-1,-1,-1,-1,-1,-1,-1})
        local read=stream(pos,last)
        local l,o,m=lt[read(lb)],ot[read(ob)],mt[read(mb)]
        local function lengths(first,base,widths)
            local rules={}
            for i,n in ipairs(widths) do
                rules[first+i-1]={base,n}
                base=base+2^n
            end
            return function(code)
                if code<first then return code+(first==32 and 3 or 0) end
                local rule=rules[code]
                return rule[1]+read(rule[2])
            end
        end
        local litlen=lengths(16,16,{1,1,1,1,2,2,3,3,4,6,7,8,9,10,11,12,13,14,15,16})
        local matchlen=lengths(32,35,{1,1,1,1,2,2,3,3,4,4,5,7,8,9,10,11,12,13,14,15,16})
        local at=1
        for i=1,count do
            local offset=2^o.symbol+read(o.symbol)
            local length=matchlen(m.symbol)
            local n=litlen(l.symbol)
            assert(at+n-1<=#literal and #output+n+length<=ceiling)
            for k=at,at+n-1 do output[#output+1]=sub(literal,k,k) end
            at=at+n
            if offset>3 then
                offset=offset-3
                rep[3],rep[2],rep[1]=rep[2],rep[1],offset
            else
                local r=offset+(n==0 and 1 or 0)
                offset=rep[r] or rep[1]-1
                if r>2 then rep[3]=rep[2] end
                if r>1 then rep[2],rep[1]=rep[1],offset end
            end
            assert(offset>=1 and offset<=#output and offset<=window)
            for _=1,length do output[#output+1]=output[#output+1-offset] end
            if i<count then
                l=lt[l.base+read(l.bits)]
                m=mt[m.base+read(m.bits)]
                o=ot[o.base+read(o.bits)]
            end
        end
        assert(read()==0)
        append(sub(literal,at))
    end
    -- History, repeat offsets and entropy tables persist across blocks of
    -- one frame only. Never publish a prefix if a later block is corrupt.
    for _=1,1024 do
        last=frame_end
        local header=number(3)
        local size,kind=floor(header/8),floor(header/2)%4
        assert(size<=block_max and kind~=3)
        last=pos+(kind==1 and 1 or size)-1
        assert(last<=frame_end)
        ceiling=math.min(expected,#output+block_max)
        if kind==0 then append(take(size))
        elseif kind==1 then append(string.rep(take(1),size))
        else compressed() end
        pos=last+1
        if header%2==1 then
            assert(last==frame_end and #output==expected)
            return table.concat(output)
        end
    end
    error('too many DB blocks')
end
