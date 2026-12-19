"""Strict PFH5 reader/writer. No third-party game assets are bundled."""
import io
from pathlib import Path
import struct


_LZ4_BLOCK_LIMITS = {4: 65536, 5: 262144, 6: 1048576, 7: 4194304}


def _decompress_lz4_frame(frame, expected):
    n = len(frame)
    if n < 11 or frame[:4] != b'\x04\x22\x4d\x18':
        raise ValueError('LZ4 压缩条目损坏')
    flg, bd = frame[4], frame[5]
    if (flg >> 6) != 1 or (flg & 0x02) or (bd & 0x8F):
        raise ValueError('LZ4 压缩条目损坏')
    block_max = _LZ4_BLOCK_LIMITS.get((bd >> 4) & 0x07)
    if block_max is None:
        raise ValueError('LZ4 压缩条目损坏')
    b_indep = bool(flg & 0x20)
    b_checksum = bool(flg & 0x10)
    c_size = bool(flg & 0x08)
    c_checksum = bool(flg & 0x04)
    if flg & 0x01:
        raise ValueError('LZ4 压缩条目不支持外部字典')
    pos = 6
    if c_size:
        if pos + 8 > n:
            raise ValueError('LZ4 压缩条目损坏')
        content_size = struct.unpack_from('<Q', frame, pos)[0]
        pos += 8
        if content_size != expected:
            raise ValueError('解压长度不匹配')
    if pos + 1 > n:
        raise ValueError('LZ4 压缩条目损坏')
    pos += 1  # header checksum
    out = bytearray()
    mv = memoryview(frame)
    while True:
        if pos + 4 > n:
            raise ValueError('LZ4 压缩条目损坏')
        header = struct.unpack_from('<I', frame, pos)[0]
        pos += 4
        if header == 0:
            break
        uncompressed = bool(header & 0x80000000)
        size = header & 0x7FFFFFFF
        if size > block_max or pos + size > n:
            raise ValueError('LZ4 压缩条目损坏')
        block_start = len(out)
        if uncompressed:
            if len(out) + size > expected:
                raise ValueError('解压大小超出限制')
            out.extend(mv[pos:pos + size])
            pos += size
        else:
            end = pos + size
            min_origin = block_start if b_indep else 0
            while pos < end:
                token = frame[pos]
                pos += 1
                lit_len = token >> 4
                if lit_len == 15:
                    while True:
                        if pos >= end:
                            raise ValueError('LZ4 压缩条目损坏')
                        extra = frame[pos]
                        pos += 1
                        lit_len += extra
                        if extra != 255:
                            break
                if pos + lit_len > end:
                    raise ValueError('LZ4 压缩条目损坏')
                if len(out) + lit_len > expected:
                    raise ValueError('解压大小超出限制')
                if lit_len:
                    out.extend(mv[pos:pos + lit_len])
                    pos += lit_len
                if pos == end:
                    break
                if pos + 2 > end:
                    raise ValueError('LZ4 压缩条目损坏')
                offset = frame[pos] | (frame[pos + 1] << 8)
                pos += 2
                if offset == 0:
                    raise ValueError('LZ4 压缩条目损坏')
                match_len = (token & 0x0F) + 4
                if (token & 0x0F) == 15:
                    while True:
                        if pos >= end:
                            raise ValueError('LZ4 压缩条目损坏')
                        extra = frame[pos]
                        pos += 1
                        match_len += extra
                        if extra != 255:
                            break
                if len(out) + match_len > expected:
                    raise ValueError('解压大小超出限制')
                start = len(out) - offset
                if start < min_origin:
                    raise ValueError('LZ4 压缩条目损坏')
                if offset >= match_len:
                    out.extend(out[start:start + match_len])
                else:
                    chunk = bytes(out[start:])
                    reps, rem = divmod(match_len, len(chunk))
                    out.extend(chunk * reps)
                    if rem:
                        out.extend(chunk[:rem])
            if len(out) - block_start > block_max:
                raise ValueError('LZ4 压缩条目损坏')
        if b_checksum:
            if pos + 4 > n:
                raise ValueError('LZ4 压缩条目损坏')
            pos += 4
    if c_checksum:
        if pos + 4 > n:
            raise ValueError('LZ4 压缩条目损坏')
        pos += 4
    if pos != n or len(out) != expected:
        raise ValueError('解压长度不匹配')
    return bytes(out)


def _decompress(data, mod_scan, remaining):
    from compression import zstd
    if len(data) < 4:
        raise ValueError('Pack 压缩条目长度被截断')
    expected = struct.unpack_from('<I', data)[0]
    if expected > 128000000 or (mod_scan and expected > remaining):
        raise ValueError('解压大小超出限制')
    magic = data[4:8]
    if magic == b'\x04\x22\x4d\x18':
        return _decompress_lz4_frame(data[4:], expected)
    if mod_scan and magic != b'\x28\xb5\x2f\xfd':
        import lzma
        # CA stores the LZMA properties after the 32-bit size.
        # Some encoders emit an end marker, others require an explicit length.
        decoded, decoder, last_err = None, None, None
        for length in (b'\xff' * 8, struct.pack('<Q', expected)):
            frame = data[4:9] + length + data[9:]
            try:
                dec = lzma.LZMADecompressor(lzma.FORMAT_ALONE, memlimit=128_000_000)
                out = dec.decompress(frame, max_length=expected + 1)
                if dec.eof and len(out) == expected and not dec.unused_data:
                    decoded, decoder = out, dec
                    break
            except lzma.LZMAError as exc:
                last_err = exc
        if decoded is None:
            raise ValueError('Mod LZMA 条目损坏') from last_err
        data = decoded
    else:
        decoder = zstd.ZstdDecompressor()
        try:
            data = decoder.decompress(data[4:], max_length=expected + 1)
        except zstd.ZstdError as exc:
            raise ValueError('Pack 压缩条目损坏或格式不支持') from exc
    if len(data) != expected or not decoder.eof or decoder.unused_data:
        raise ValueError('解压长度不匹配')
    return data


def _read_pack_stream(f, total, label, select, *, mod_scan=False, index_entry=None, on_skip=None):
    result = {}
    header = f.read(28)
    if len(header) != 28 or header[:4] != b'PFH5':
        raise ValueError(f'不支持的 Pack 格式：{label}')
    flags, deps, dep_size, count, index_size, _ = struct.unpack('<6I', header[4:])
    if flags & ~0x4f or count > 200000 or index_size > 64000000:
        raise ValueError('不支持的 Pack 标记或索引过大')
    if mod_scan and deps and 0 < dep_size <= 1048576:
        # Only skip the dependency names. Never follow a path supplied by a mod.
        names = f.read(dep_size)
        if len(names) != dep_size or not names.endswith(b'\0') or names.count(b'\0') != deps:
            raise ValueError('无效的 Pack 依赖清单')
    elif deps or dep_size:
        raise ValueError('当前不支持带强制依赖的 Pack')
    index = f.read(index_size)
    if len(index) != index_size:
        raise ValueError('Pack 索引被截断')
    pos, offset = 0, 28 + dep_size + index_size
    remaining = 128_000_000
    seen = {}
    for _ in range(count):
        if pos + (9 if flags & 64 else 5) > len(index):
            raise ValueError('Pack 条目被截断')
        size = struct.unpack_from('<I', index, pos)[0]
        pos += 4
        if flags & 64:
            pos += 4
        compressed = index[pos]
        pos += 1
        end = index.find(b'\0', pos)
        if end < 0:
            raise ValueError('Pack 条目名称被截断')
        raw_name = index[pos:end]
        pos = end + 1
        encoded = True
        try:
            name = raw_name.decode('utf-8').replace('/', '\\')
        except UnicodeDecodeError:
            if not mod_scan:
                raise ValueError('Pack 条目名称编码无效')
            name = raw_name.decode('latin-1').replace('/', '\\')
            encoded = False
        # Structural errors invalidate offsets or paths for the whole archive.
        if any(p in ('', '.', '..') or ':' in p for p in name.split('\\')):
            raise ValueError('非法或重复 Pack 路径：' + name)
        key = name.lower()
        duplicate = key in seen
        if duplicate and on_skip is None:
            raise ValueError('非法或重复 Pack 路径：' + name)
        original = seen.setdefault(key, name)
        if offset + size > total or compressed not in (0, 1):
            raise ValueError('Pack 数据被截断或压缩标记错误')
        start = offset
        offset += size
        if index_entry is not None:
            index_entry(name, size)
        if not select(name):
            if duplicate:
                on_skip(name, '忽略重复索引')
            continue
        if not encoded and on_skip is None:
            raise ValueError('模组关键条目名称编码无效')
        if mod_scan and size > remaining:
            raise ValueError('模组所选数据超出读取上限')
        f.seek(start)
        data = f.read(size)
        if len(data) != size:
            raise ValueError('Pack 数据被截断')
        try:
            if not encoded:
                raise ValueError('模组关键条目名称编码无效')
            if compressed:
                data = _decompress(data, mod_scan, remaining)
        except ValueError as exc:
            if on_skip is None:
                raise
            # A failed decoder may already have expanded the whole frame.
            # Invalid size declarations are rejected before decoding.
            cost = size
            if compressed and encoded and size >= 4:
                expected = struct.unpack_from('<I', data)[0]
                if expected <= remaining:
                    cost = max(cost, expected)
            remaining -= cost
            result.pop(original, None)
            on_skip(name, str(exc))
            continue
        remaining -= len(data)
        if duplicate:
            if result.get(original) == data:
                on_skip(name, '相同内容只保留一份')
            else:
                # Never pick a winner for different or undecodable copies.
                result.pop(original, None)
                on_skip(name, '同路径内容冲突，已排除全部副本')
        else:
            result[name] = data
    if pos != len(index) or offset != total:
        raise ValueError('Pack 长度不匹配')
    return result


_PACK_CACHE = {}


def read_pack(path, select=lambda name: True, *, mod_scan=False, index_entry=None, on_skip=None):
    """Read selected entries. Only preload sources opt into on_skip(name, reason)."""
    if on_skip is not None and not mod_scan:
        raise ValueError('仅允许第三方 Mod 扫描跳过异常条目')
    p = Path(path)
    st = p.stat()
    # Cache parsed entries for large vanilla packs (e.g. db.pack) to avoid
    # 30+ redundant index parses and Zstd decompressions during a single build.
    if not mod_scan and index_entry is None and st.st_size >= 1_000_000 and p.name.casefold() == 'db.pack':
        identity = (st.st_dev, st.st_ino) if st.st_ino else str(p.resolve()).casefold()
        key = (identity, st.st_size, st.st_mtime_ns)
        cached = _PACK_CACHE.get(key)
        if cached is None:
            with p.open('rb') as f:
                cached = _read_pack_stream(f, st.st_size, path, lambda _: True, mod_scan=False)
            if len(_PACK_CACHE) >= 8:
                _PACK_CACHE.clear()
            _PACK_CACHE[key] = cached
        return {name: data for name, data in cached.items() if select(name)}
    with p.open('rb') as f:
        return _read_pack_stream(f, st.st_size, path, select, mod_scan=mod_scan, index_entry=index_entry, on_skip=on_skip)


def read_pack_bytes(payload, select=lambda name: True, *, mod_scan=False, index_entry=None):
    """Read a PFH5 pack directly from bytes without touching the filesystem."""
    buf = io.BytesIO(payload)
    return _read_pack_stream(buf, len(payload), '<memory>', select, mod_scan=mod_scan, index_entry=index_entry)


def _compressed_entry(name, data):
    # Use the same file families and framing as native db, script and loc
    # packs. Leave startpos, UI layouts, small records and markers untouched.
    if not (4096 <= len(data) <= 128000000 and
            (name.startswith('db\\') or name.endswith(('.lua', '.loc')))):
        return data, 0
    from compression import zstd
    option = zstd.CompressionParameter
    frame = zstd.compress(data, options={
        option.compression_level: 3, option.checksum_flag: 1, option.content_size_flag: 0,
    })
    if len(frame) + 4 > len(data) * 7 // 8:
        return data, 0
    return struct.pack('<I', len(data)) + frame, 1


def write_pack(files, pack_type=4, *, compress=False, strict=False):
    index, payload, seen = bytearray(), bytearray(), set()
    normalized = []
    for raw_name, data in files.items():
        name = raw_name.replace('/', '\\')
        if strict:
            parts = name.split('\\')
            if '\0' in name or any(p in ('', '.', '..') or ':' in p for p in parts) or name.lower() in seen:
                raise ValueError('非法或重复 Pack 路径：' + raw_name)
            seen.add(name.lower())
        normalized.append((name, data))
    for name, data in sorted(normalized, key=lambda kv: kv[0].lower()):
        data, flag = _compressed_entry(name, data) if compress else (data, 0)
        index += struct.pack('<IB', len(data), flag) + name.encode('utf-8') + b'\0'
        payload += data
    return b'PFH5' + struct.pack('<6I', pack_type, 0, 0, len(normalized), len(index), 0) + index + payload


def db_header(data):
    try:
        pos, version = 0, 0
        if data[:4] == b'\xfd\xfe\xfc\xff':
            length = struct.unpack_from('<H', data, 4)[0]
            pos = 6 + length * 2
        if data[pos:pos+4] == b'\xfc\xfd\xfe\xff':
            version = struct.unpack_from('<I', data, pos + 4)[0]
            pos += 8
        if data[pos:pos+1] != b'\x01':
            raise ValueError('不支持的 DB 表头')
        rows = struct.unpack_from('<I', data, pos + 1)[0]
        return version, rows, pos + 5
    except (struct.error, IndexError) as exc:
        raise ValueError('DB 表头被截断或格式损坏') from exc
