"""UE 贴图解码（只读）。

流程：uasset 导出表 → 导出数据（uexp/内联）→ FTexturePlatformData → mip0 → 像素解码。
布局依据 CUE4Parse 的 FTexturePlatformData / FTexture2DMipMap / FByteBulkDataHeader 序列化顺序。
只解 mip0（预览用），BC 系列借 Pillow 的 DDS 解码器，ASTC / ETC / PVRTC 暂不支持。
"""
from __future__ import annotations

import io
import struct

from .uasset import UAssetError, _Reader, parse_uasset

# ---- EBulkDataFlags ----
BULK_AT_END = 1 << 0        # PayloadAtEndOfFile
BULK_ZLIB = 1 << 1          # SerializeCompressedZLIB
BULK_UNUSED = 1 << 5
BULK_INLINE = 1 << 6        # ForceInlinePayload
BULK_SEPARATE = 1 << 8      # PayloadInSeperateFile（引擎里的拼写就是这样）
BULK_OPTIONAL = 1 << 11
BULK_SIZE64 = 1 << 13
BULK_BAD_VERSION = 1 << 15
BULK_NO_FIXUP = 1 << 16

# ---- 像素格式 → 每像素字节数（块压缩按块算）----
BC1 = {"PF_DXT1", "PF_BC1"}
BC3 = {"PF_DXT3", "PF_DXT5", "PF_BC2", "PF_BC3"}
BC4 = {"PF_BC4"}
BC5 = {"PF_BC5", "PF_ATI2"}
BC7 = {"PF_BC7"}
RGBA8 = {"PF_B8G8R8A8", "PF_R8G8B8A8"}
L8 = {"PF_G8", "PF_L8", "PF_R8"}
A8 = {"PF_A8"}
HDR = {"PF_FloatRGBA", "PF_A16B16G16R16F"}
ASTC_PREFIX = ("PF_ASTC_",)
ETC_PREFIX = ("PF_ETC", "PF_EAC")

_DDS_DXGI = {"PF_BC4": 80, "PF_BC5": 83, "PF_BC7": 98}
_DDS_FOURCC = {"PF_DXT1": b"DXT1", "PF_BC1": b"DXT1", "PF_DXT3": b"DXT3",
               "PF_DXT5": b"DXT5", "PF_BC2": b"DXT3", "PF_BC3": b"DXT5"}


class TextureError(RuntimeError):
    pass


def _block_size(fmt: str, w: int, h: int) -> int:
    bw, bh = max(1, (w + 3) // 4), max(1, (h + 3) // 4)
    if fmt in BC1 or fmt in BC4:
        return bw * bh * 8
    if fmt in BC3 or fmt in BC5 or fmt in BC7:
        return bw * bh * 16
    return 0


def _raw_size(fmt: str, w: int, h: int) -> int:
    bs = _block_size(fmt, w, h)
    if bs:
        return bs
    if fmt in RGBA8:
        return w * h * 4
    if fmt in L8 or fmt in A8:
        return w * h
    if fmt in HDR:
        return w * h * 8
    return 0


def _dds(data: bytes, w: int, h: int, fmt: str) -> bytes:
    """把裸 BC 数据包一层 DDS 头，交给 Pillow 解码。"""
    hdr = bytearray(128)
    hdr[0:4] = b"DDS "
    hdr[4:8] = (124).to_bytes(4, "little")
    hdr[8:12] = (0x1 | 0x2 | 0x4 | 0x1000 | 0x80000).to_bytes(4, "little")
    hdr[12:16] = h.to_bytes(4, "little")
    hdr[16:20] = w.to_bytes(4, "little")
    hdr[20:24] = len(data).to_bytes(4, "little")
    hdr[28:32] = (1).to_bytes(4, "little")          # mipMapCount
    hdr[76:80] = (32).to_bytes(4, "little")         # pixelformat size
    if fmt in _DDS_DXGI:
        hdr[80:84] = (0x4).to_bytes(4, "little")    # DDPF_FOURCC
        hdr[84:88] = b"DX10"
        extra = (_DDS_DXGI[fmt]).to_bytes(4, "little") + (3).to_bytes(4, "little") + b"\x00" * 16
        hdr[108:112] = (0x1000).to_bytes(4, "little")
        return bytes(hdr) + extra + data
    hdr[80:84] = (0x4).to_bytes(4, "little")
    hdr[84:88] = _DDS_FOURCC.get(fmt, b"DXT1")
    hdr[108:112] = (0x1000).to_bytes(4, "little")
    return bytes(hdr) + data


def decode_pixels(data: bytes, w: int, h: int, fmt: str):
    """返回 PIL.Image（RGB/RGBA）。"""
    from PIL import Image

    need = _raw_size(fmt, w, h)
    if not need:
        raise TextureError(f"像素格式 {fmt} 暂不支持解码")
    if len(data) < need:
        raise TextureError(f"像素数据不足（需要 {need} 字节，实际 {len(data)}）")
    data = data[:need]

    if fmt in _DDS_DXGI or fmt in _DDS_FOURCC:
        im = Image.open(io.BytesIO(_dds(data, w, h, fmt)))
        im.load()
        return im.convert("RGBA" if fmt not in BC4 else "L")

    if fmt == "PF_B8G8R8A8":
        im = Image.frombuffer("RGBA", (w, h), data, "raw", "BGRA", 0, 1)
        return im.convert("RGBA")

    if fmt in ("PF_R8G8B8A8",):
        return Image.frombuffer("RGBA", (w, h), data, "raw", "RGBA", 0, 1)

    if fmt in L8:
        return Image.frombuffer("L", (w, h), data, "raw", "L", 0, 1)

    if fmt in A8:
        return Image.frombuffer("L", (w, h), data, "raw", "L", 0, 1)

    if fmt in HDR:
        # 半浮点 RGBA → 8bit：按线性到 sRGB 近似换算（预览够用）
        out = bytearray(w * h * 3)
        unpack = struct.Struct("<eeee").unpack_from
        for i in range(w * h):
            r, g, b, a = unpack(data, i * 8)
            o = i * 3
            out[o] = _srgb(r)
            out[o + 1] = _srgb(g)
            out[o + 2] = _srgb(b)
        return Image.frombytes("RGB", (w, h), bytes(out))

    raise TextureError(f"像素格式 {fmt} 暂不支持解码")


def _srgb(v: float) -> int:
    if v != v:
        return 0
    v = max(0.0, min(1.0, v))
    s = 12.92 * v if v <= 0.0031308 else 1.055 * (v ** (1 / 2.4)) - 0.055
    return int(round(s * 255))


def _read_bulk(r: _Reader, ue4: int, ue5: int) -> dict:
    """FByteBulkDataHeader：flags / 长度 / 偏移。"""
    flags = r.u32()
    if flags & BULK_SIZE64:
        count = r.i64()
        size = r.i64()
    else:
        count = r.i32()
        size = r.u32()
    offset = r.i64() if (ue5 or ue4 >= 263) else r.i32()   # BULKDATA_AT_LARGE_OFFSETS
    if flags & BULK_BAD_VERSION:
        r.skip(2)
        flags &= ~BULK_BAD_VERSION
    if flags & (1 << 14):        # DuplicateNonOptionalPayload
        r.skip(4)
        r.skip(8 if (flags & BULK_SIZE64) else 4)
        r.skip(8 if (ue5 or ue4 >= 263) else 4)
    return {"flags": flags, "count": count, "size": size, "offset": offset}


def parse_platform_data(buf: bytes, ue4: int, ue5: int) -> dict:
    """FTexturePlatformData（cooked）。"""
    r = _Reader(buf)
    size_x = r.i32()
    size_y = r.i32()
    packed = r.u32()
    fmt = r.fstring()
    if packed & (1 << 30):                    # HasOptData
        r.u32(); r.u32()                      # ExtData / NumMipsInTail
    if packed & (1 << 29):                    # HasCpuCopy（UE5.4+）
        raise TextureError("贴图带 CPU 副本（UE5.4+），暂不支持")
    first_mip = r.i32()
    mip_count = r.i32()
    if not (0 <= mip_count <= 64):
        raise TextureError(f"mip 数量异常（{mip_count}）")
    mips = []
    for _ in range(mip_count):
        if ue5 <= 0 and ue4 >= 143:           # UE4 熟包：每个 mip 前有 1 字节 cooked 标记
            r.u8()
        bulk = _read_bulk(r, ue4, ue5)
        mw = r.i32(); mh = r.i32()
        mz = r.i32() if (ue5 or ue4 >= 500) else 1
        mips.append({"width": mw, "height": mh, "depth": mz, **bulk})
        # 内联像素紧跟 mip 头，跳过它才能继续读后面的字段
        if bulk["flags"] & BULK_INLINE and not (bulk["flags"] & (BULK_SEPARATE | BULK_OPTIONAL | BULK_AT_END)):
            r.skip(bulk["size"])
    virtual = False
    if ue5 or ue4 >= 504:                     # 虚拟贴图（UE4.23+）末尾 1 字节
        try:
            virtual = bool(r.u8())
        except UAssetError:
            virtual = False
    if mips:
        size_x, size_y = mips[0]["width"], mips[0]["height"]
    return {"width": size_x, "height": size_y, "slices": packed & ((1 << 30) - 1),
            "pixel_format": fmt, "first_mip": first_mip, "mips": mips, "virtual": virtual}


def _export_payload(uasset: bytes, info: dict, ps) -> tuple[bytes, dict]:
    """把导出数据的可读视图拼出来（内联在 uasset 里，或落在 uexp）。"""
    exports = info.get("exports") or []
    if not exports:
        raise TextureError("包内没有导出对象")
    exp = exports[0]
    size = int(exp.get("serial_size") or 0)
    offset = int(exp.get("serial_offset") or 0)
    if size <= 0:
        raise TextureError("导出数据为空")
    entry = (info.get("_entry") or "")
    uexp = ""
    if entry.endswith(".uasset"):
        uexp = ps.read_optional(entry[:-7] + ".uexp")
    if uexp:
        shift = max(0, offset - len(uasset))
        data = uexp[shift:shift + size]
        if len(data) >= 16:
            return data, {"in": "uexp", "offset": shift, "size": size}
        raise TextureError("uexp 数据不完整（可能是 Oodle 压缩，缺 oo2core 动态库）")
    data = uasset[offset:offset + size]
    if len(data) < 16:
        raise TextureError("导出数据不完整（需要 .uexp 或 Oodle 动态库）")
    return data, {"in": "uasset", "offset": offset, "size": size}


def read_texture(ps, entry: str, info: dict | None = None) -> dict:
    """读资源 → 贴图元信息 + 解码图（PIL.Image）。"""
    uasset = ps.read(entry)
    if info is None:
        info = parse_uasset(uasset, with_names=True)
    info["_entry"] = entry
    s = info["summary"]
    payload, where = _export_payload(uasset, info, ps)
    pdata = parse_platform_data(payload, s["ue4"], s["ue5"])
    fmt = pdata["pixel_format"]
    if fmt.startswith(ASTC_PREFIX) or fmt.startswith(ETC_PREFIX) or fmt.startswith("PF_PVRTC"):
        raise TextureError(f"像素格式 {fmt}（移动端压缩）暂不支持解码")
    if pdata["virtual"]:
        raise TextureError("虚拟贴图（VT）暂不支持解码")
    if not pdata["mips"]:
        raise TextureError("没有 mip 数据")
    mip = pdata["mips"][0]
    w, h = mip["width"], mip["height"]
    need = _raw_size(fmt, w, h)
    raw = b""
    flags = mip["flags"]
    if flags & BULK_UNUSED or mip["size"] == 0:
        raise TextureError("该 mip 没有像素数据")
    if flags & BULK_SEPARATE:
        ub = ps.read_optional(entry[:-7] + ".ubulk") if entry.endswith(".uasset") else b""
        if not ub:
            raise TextureError("缺少 .ubulk（像素数据外置，或需要 oo2core 动态库）")
        raw = ub[mip["offset"]:mip["offset"] + mip["size"]]
    elif flags & BULK_OPTIONAL:
        ub = ps.read_optional(entry[:-7] + ".uptnl") if entry.endswith(".uasset") else b""
        raw = ub[mip["offset"]:mip["offset"] + mip["size"]]
    else:
        # 内联：偏移相对导出数据所在的流（uexp / uasset）
        rel = mip["offset"] - where["offset"]
        if rel < 0:
            rel = 0
        raw = payload[rel:rel + mip["size"]]
    if not raw or len(raw) < min(need, mip["size"]):
        raise TextureError("像素数据读取不完整（可能是 Oodle 压缩，需要 oo2core 动态库）")
    if flags & BULK_ZLIB:
        import zlib
        raw = zlib.decompress(raw)
    img = decode_pixels(raw, w, h, fmt)
    return {"image": img, "width": w, "height": h, "pixel_format": fmt,
            "mip_count": len(pdata["mips"]), "first_mip": pdata["first_mip"],
            "slices": pdata["slices"], "container": where}


def to_png(img, max_side: int = 0) -> bytes:
    if max_side and max(img.size) > max_side:
        scale = max_side / max(img.size)
        img = img.resize((max(1, int(img.width * scale)), max(1, int(img.height * scale))),
                         1)  # LANCZOS
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()
